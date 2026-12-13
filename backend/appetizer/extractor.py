# extractor.py — metadata extraction from AppImages (stdlib only).
#
# Derived from GearLever (c) mijorus, GPL-3.0.
#
# The AppImage is NEVER executed. There is exactly one extraction method:
# the pure-Python squashfs reader (squashfs.py), no external tool.
#
# There are no external fallbacks by design. A highly compressed AppImage
# can expand far past any quota, so the only safe extraction is in-place:
# per-file reads, size-capped, with nothing written to disk. An external
# writer (unsquashfs/bsdtar) would materialise the full expanded tree
# before any aggregate quota could be checked - exactly the hole this
# module exists to close. An image the stdlib reader cannot parse is
# refused outright rather than handed to an unquota-checkable writer.
#
# Icon discovery order (.DirIcon, then root <icon>, then hicolor) mirrors
# GearLever's AppImageProvider._load_appimage_metadata.

import logging
import os
import re
import shutil
import struct
import tempfile
from dataclasses import dataclass
from typing import Optional

from . import elf
from .desktop_entry import DesktopEntry
from .icon import sanitize_icon
from .squashfs import SquashfsReader, SquashfsError
from .utils import get_file_hash

MAX_ICON_BYTES = 8 * 1024 * 1024

# Extraction quotas (aggregate, enforced on the pre-extraction superblock
# listing before anything reads the image).
# LOCAL PATCH (upstream glasschan/appimage-for-omarchy#67): 20_000 is too low
# for large runtime trees — Rayforge 1.14.0 carries 32,472 inodes. Raised to
# 500_000 for headroom over whole-class Electron/Qt runtimes; the byte cap and
# per-block decompress caps are unchanged, so an extraction bomb is still
# bounded by 512 MiB of stored payload.
MAX_EXTRACT_FILES = 500_000
MAX_EXTRACT_BYTES = 512 * 1024 * 1024

# Shared total-failure verdict for _open_source.
_CANNOT_EXTRACT = ('Could not extract the AppImage (stdlib squashfs '
                   'reader); the image uses an unsupported compression '
                   'or is not a type-2 AppImage')

# The desktop entry's Icon value is untrusted: name-based icon candidates
# are only built for this strict shape (no separators, no traversal).
_ICON_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')

_TEMP_DIRS = []


def new_temp_dir(prefix: str = 'appimage-') -> str:
    d = tempfile.mkdtemp(prefix=prefix)
    _TEMP_DIRS.append(d)
    return d


def temp_dirs_snapshot() -> tuple:
    """Point-in-time copy of the registered temp dirs, for scoped cleanup
    (cli.run_update removes exactly the dirs its own pipeline added)."""
    return tuple(_TEMP_DIRS)


def remove_temp_dir(path: str):
    """Remove ONE registered temp dir and drop it from the global registry.

    Unlike cleanup_temp_dirs() it touches only the named dir, so
    cli.run_update's snapshot-delta pattern is correct only when one
    update runs at a time."""
    try:
        _TEMP_DIRS.remove(path)
    except ValueError:
        pass
    shutil.rmtree(path, ignore_errors=True)


def cleanup_temp_dirs():
    """Process-exit backstop: wipe every registered temp dir. Only main()
    (and the detached async job's own exit path) may call this; a library
    caller must use remove_temp_dir()/temp_dirs_snapshot()."""
    for d in _TEMP_DIRS:
        shutil.rmtree(d, ignore_errors=True)
    _TEMP_DIRS.clear()


def looks_like_desktop(data: bytes) -> bool:
    try:
        return b'[Desktop Entry]' in data[:4096]
    except Exception:
        return False


def image_format(data: bytes) -> Optional[str]:
    """Crude content-type probe for the formats we care about."""
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    head = data[:512].lstrip()
    if b'<svg' in head or head.startswith(b'<?xml'):
        return 'image/svg+xml'
    if looks_like_desktop(data):
        return 'application/x-desktop'
    try:
        text = data[:4096].decode('utf-8')
        if '\x00' not in text and '/' in text:
            return 'text/plain'  # possible symlink stored as a text path
    except UnicodeDecodeError:
        pass
    return None


class _VfsSource:
    """File source backed by the pure-Python squashfs reader."""

    def __init__(self, appimage_path: str):
        offset = elf.get_squashfs_offset(appimage_path)
        self.reader = SquashfsReader(appimage_path, offset)
        self.root = '/'

    def close(self):
        try:
            self.reader.close()
        except Exception:
            pass

    def root_entries(self):
        for name, _ref, _type in self.reader.list_dir(self.root):
            yield name

    def list_dir(self, path):
        """Names of the entries in an in-image directory, in the
        reader's own order. Empty when the directory is missing."""
        try:
            return [name for name, _ref, _type in self.reader.list_dir(path)]
        except (SquashfsError, FileNotFoundError):
            return []

    def exists(self, path: str) -> bool:
        try:
            self.reader._resolve(path, follow_final_symlink=False)
            return True
        except (FileNotFoundError, SquashfsError):
            return False

    def is_symlink(self, path: str) -> bool:
        try:
            self.reader.readlink(path)
            return True
        except (SquashfsError, FileNotFoundError):
            return False

    def resolve_symlink(self, path: str) -> str:
        """Follow the symlink chain at `path` and return the final
        image-absolute target, or '' on failure."""
        current = path
        for _ in range(8):  # chain depth guard
            try:
                target = self.reader.readlink(current)
            except (SquashfsError, FileNotFoundError):
                return ''
            if not target.startswith('/'):
                current = os.path.normpath(
                    os.path.join(os.path.dirname(current), target))
            else:
                current = os.path.normpath(target)
            if not self.is_symlink(current):
                return current
        return ''

    def read(self, path: str, max_size: int = MAX_ICON_BYTES) -> Optional[bytes]:
        try:
            return self.reader.read_file(path, max_size=max_size)
        except (SquashfsError, FileNotFoundError) as e:
            logging.debug('vfs read %s failed: %s', path, e)
            return None


@dataclass
class ExtractedAppImage:
    extraction_folder: str = ''
    desktop_entry: Optional[DesktopEntry] = None
    appimage_file: str = ''
    desktop_file: Optional[str] = None      # path of copied .desktop
    icon_file: Optional[str] = None         # path of copied icon
    md5: str = ''


def _superblock_quota(appimage_path: str, offset: int) -> tuple:
    """(inode_count, stored_filesystem_bytes) from the squashfs
    superblock.

    Binary filesystem metadata never echoes entry names, so crafted
    filenames cannot inject fake records or bend the quota inputs. Raises
    SquashfsError when the superblock cannot be read: extraction must
    never run without a quota-checkable preflight."""
    reader = None
    try:
        reader = SquashfsReader(appimage_path, offset)
        return reader.inode_count, reader.bytes_used_total
    except Exception as e:
        raise SquashfsError(
            'cannot preflight extraction quotas from the squashfs '
            f'superblock ({e}); refusing to extract without bounds') from e
    finally:
        if reader is not None:
            reader.close()


def _enforce_quotas(files: int, total_bytes: int):
    """Fail closed when the superblock already shows an extraction bomb.
    total_bytes is the STORED filesystem length; uncompressed volume is
    bounded separately by per-block decompress caps and read_file's
    declared-size guards."""
    if files > MAX_EXTRACT_FILES:
        raise SquashfsError(f'extraction quota exceeded: superblock shows '
                            f'{files} inodes (max {MAX_EXTRACT_FILES})')
    if total_bytes > MAX_EXTRACT_BYTES:
        raise SquashfsError(f'extraction quota exceeded: image stores '
                            f'{total_bytes} bytes '
                            f'(max {MAX_EXTRACT_BYTES})')


def _open_source(appimage_path: str) -> tuple:
    """Return (source, None). Raises on total failure.

    The stdlib reader is the only extraction method: the only safe way to
    read an untrusted image is in place (per-file, size-capped, nothing
    written to disk). There is deliberately no external-extractor fallback:
    it would materialise the whole expanded tree before any aggregate
    quota could be checked. An image the stdlib reader cannot parse is
    refused outright — it is not a type-2 AppImage the stdlib can bound.
    """
    # Quota preflight from the superblock BEFORE anything reads the image:
    # one verdict shared by every path, the stdlib VFS reader included.
    # An unreadable superblock means the image cannot be quota-checked at
    # all, so extraction is refused outright.
    try:
        offset = elf.get_squashfs_offset(appimage_path)
        _enforce_quotas(*_superblock_quota(appimage_path, offset))
    except SquashfsError:
        raise
    except (struct.error, ValueError, OSError) as e:
        # cannot locate or read the image (not a type-2 AppImage, ELF
        # malformations): same total-failure verdict
        logging.info('quota preflight impossible (%s)', e)
        raise SquashfsError(_CANNOT_EXTRACT) from e

    try:
        return _VfsSource(appimage_path), None
    except (SquashfsError, struct.error, ValueError, OSError) as e:
        logging.info('stdlib squashfs reader failed (%s); refusing '
                     'rather than handing the image to an unbounded '
                     'external writer', e)
        raise SquashfsError(_CANNOT_EXTRACT) from e

def _parse_desktop_data(data):
    """One desktop-entry blob → a parsed entry with a Name, or None."""
    if not data or not looks_like_desktop(data):
        return None
    try:
        entry = DesktopEntry(content=data.decode('utf-8',
                                                errors='replace'))
    except Exception:
        return None
    if not entry.getName():
        return None
    return entry


def _find_desktop_file(source) -> tuple:
    """First parseable desktop entry: (name, entry).

    Root-level *.desktop entries are authoritative — a root symlink that
    resolves is the normal AppDir shape and wins. If none yields a
    parseable entry, fall back to /usr/share/applications/*.desktop (the
    standard in-image location for entries the root symlinks point at).
    Only the first sorted parseable fallback is picked; everything
    downstream still treats it as untrusted metadata.
    """
    for name in sorted(source.root_entries()):
        if not name.endswith('.desktop'):
            continue
        entry = _parse_desktop_data(source.read('/' + name,
                                                max_size=256 * 1024))
        if entry is not None:
            return name, entry
    list_dir = getattr(source, 'list_dir', None)
    if list_dir is None:
        return None, None
    for name in sorted(list_dir('/usr/share/applications')):
        if not name.endswith('.desktop'):
            continue
        entry = _parse_desktop_data(source.read(
            '/usr/share/applications/' + name, max_size=256 * 1024))
        if entry is not None:
            return name, entry
    return None, None


def _safe_icon_base(icon_name: str) -> str:
    """Sanitized icon name from the desktop entry's untrusted Icon value
    ('' when unsafe): extension stripped, then a strict shape check —
    the value feeds theme-path construction and must never traverse or
    point at absolute paths."""
    base = re.sub(r'\.(png|svg)$', '', icon_name or '')
    if base in ('.', '..') or not _ICON_NAME_RE.match(base):
        return ''
    return base


def _find_icon(source, icon_name: str) -> Optional[bytes]:
    """Icon discovery, mirroring GearLever's order: .DirIcon first, then
    root <icon>.svg / <icon>.png, then hicolor theme paths."""
    candidates = []

    # 1) .DirIcon — may be a symlink (follow the chain) or a text file
    # holding a path to the real icon (GearLever's 'text/plain' case).
    # The symlink case is independent of whether /.DirIcon itself reads:
    # a symlink stored as a small text target may or may not decode as
    # image bytes, so we never gate the symlink branch on a read.
    if source.is_symlink('/.DirIcon'):
        target = source.resolve_symlink('/.DirIcon')
        if target:
            candidates.append(target)
    else:
        diricon = source.read('/.DirIcon', max_size=64 * 1024)
        if diricon is not None:
            fmt = image_format(diricon)
            if fmt in ('image/png', 'image/svg+xml'):
                candidates.append('/.DirIcon')
            elif fmt == 'text/plain':
                # the text path is untrusted: strip it to image-absolute
                # components and refuse any '..' traversal
                possible = diricon.decode('utf-8', 'replace').strip()
                parts = [p for p in possible.split('/')
                         if p not in ('', '.')]
                if parts and '..' not in parts:
                    possible = '/' + '/'.join(parts)
                    if source.exists(possible):
                        candidates.append(possible)

    # 2) root-level <icon>.svg / <icon>.png (svg preferred); the Icon
    #    value is untrusted, so unsafe names skip the name-based
    #    candidates entirely
    base = _safe_icon_base(icon_name)
    if base:
        candidates += [f'/{base}.svg', f'/{base}.png']

        # 3) hicolor theme locations inside the image
        icons_prefix = '/usr/share/icons/hicolor'
        candidates += [
            f'{icons_prefix}/scalable/apps/{base}.svg',
            f'{icons_prefix}/512x512/apps/{base}.png',
            f'{icons_prefix}/256x256/apps/{base}.png',
            f'{icons_prefix}/128x128/apps/{base}.png',
            f'{icons_prefix}/96x96/apps/{base}.png',
        ]

    for path in candidates:
        if not source.exists(path):
            continue
        # name-based candidates may themselves be in-root symlinks (a
        # common layout: /icon.png -> usr/share/icons/app.png).
        # read never follows a final symlink, so resolve the chain first
        # (containment enforced inside resolve_symlink)
        read_path = path
        if source.is_symlink(path):
            target = source.resolve_symlink(path)
            if not target:
                continue
            read_path = target
        data = source.read(read_path)
        if data:
            fmt = image_format(data)
            if fmt in ('image/png', 'image/svg+xml'):
                # MAX_ICON_BYTES bounds the STORED bytes only; what the
                # decoder materialises is a different quantity, so the
                # bytes are sanitised before they can become a file the
                # shell decodes. Refused icons fall through to the next
                # candidate.
                safe = sanitize_icon(data, fmt)
                if safe:
                    return safe

    return None


def read_desktop_entry_in_place(appimage_path: str) -> tuple:
    """(name, version) read straight from the embedded desktop entry,
    fully in place: the root-level *.desktop files (and, when none is
    parseable, the /usr/share/applications/ fallback) are read, size
    capped, in memory. Nothing is extracted to disk, no external tool
    runs, and the AppImage is never executed. Used by
    --preview-integrate.

    The same superblock quota preflight as _open_source runs first.

    Returns ('', '') when the image cannot be read in place: preview
    metadata is advisory and never fatal."""
    try:
        offset = elf.get_squashfs_offset(appimage_path)
        _enforce_quotas(*_superblock_quota(appimage_path, offset))
    except Exception as e:
        logging.info('in-place metadata read impossible for %s (%s)',
                     appimage_path, e)
        return '', ''

    try:
        source = _VfsSource(appimage_path)
    except Exception as e:
        logging.info('stdlib reader failed for %s (%s)', appimage_path, e)
        return '', ''

    try:
        _desktop_name, entry = _find_desktop_file(source)
    finally:
        source.close()

    if not entry:
        return '', ''
    return (entry.getName() or '',
            entry.get('X-AppImage-Version') or '')


def read_icon_in_place(appimage_path: str) -> Optional[bytes]:
    """The sanitised icon bytes the AppImage ships, or None when it ships
    none.

    Fully in place: only the desktop entry (root-level, or the
    /usr/share/applications/ fallback when none parses) and the icon it
    implies are read, size capped, in memory — nothing is extracted to
    disk, no external tool runs, and the AppImage is never executed.
    The same discovery order and sanitisation the install path uses
    (.DirIcon, then root <icon>.svg / <icon>.png, then the hicolor
    paths), so what this returns is exactly what an install would write.

    The same superblock quota preflight as _open_source runs first.

    Returns None (never raises) when the image cannot be read in place
    or carries no usable icon, so the caller can report honestly rather
    than claim the image ships an icon it does not."""
    try:
        offset = elf.get_squashfs_offset(appimage_path)
        _enforce_quotas(*_superblock_quota(appimage_path, offset))
    except Exception as e:
        logging.info('in-place icon read impossible for %s (%s)',
                     appimage_path, e)
        return None

    try:
        source = _VfsSource(appimage_path)
    except Exception as e:
        logging.info('stdlib reader failed for %s (%s)', appimage_path, e)
        return None

    try:
        _desktop_name, entry = _find_desktop_file(source)
        if not entry:
            return None
        icon_data = _find_icon(source, entry.getIcon())
    finally:
        source.close()

    return icon_data


def _load_dwarfs_metadata(appimage_path: str) -> ExtractedAppImage:
    """Synthesize a minimal .desktop entry for a DwarFS AppImage.

    DwarFS AppImages carry a DWARFS payload (u-runtime) instead of SquashFS
    at the section-header-table offset, which the squashfs-only readers in
    this module cannot parse. Nothing inside the image is executed, read or
    extracted: the synthesized entry is built from the file name alone, and
    the image it points at is left byte-for-byte untouched. No version is
    invented - a DwarFS image carries no readable X-AppImage-Version, so the
    synthesized entry carries none either, and no icon is claimed since the
    image cannot be read at all."""
    tmp_folder = new_temp_dir('gearlever_appimage_')

    result = ExtractedAppImage()
    result.extraction_folder = tmp_folder
    result.appimage_file = appimage_path
    result.md5 = get_file_hash(appimage_path, 'md5')

    name = re.sub(r'\.appimage$', '',
                  os.path.basename(appimage_path), 1, re.IGNORECASE)

    desktop_file = os.path.join(tmp_folder, 'app.desktop')
    entry = DesktopEntry()
    entry.Name.default_text = name
    entry.set('Type', 'Application')
    entry.Exec = appimage_path
    with os.fdopen(os.open(desktop_file,
                           os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                           0o666), 'w', encoding='utf-8') as f:
        f.write(entry.get_text())
    result.desktop_entry = entry
    result.desktop_file = desktop_file

    return result


def load_appimage_metadata(appimage_path: str) -> ExtractedAppImage:
    """Extract .desktop + icon from an AppImage into a fresh temp folder.

    The temp folder is keyed by the file's md5 like upstream.

    DwarFS AppImages carry a DWARFS payload instead of SquashFS: no
    metadata can be extracted, so a minimal synthesized entry is returned
    instead (the image is never executed or extracted)."""
    if elf.has_dwarfs_payload(appimage_path):
        return _load_dwarfs_metadata(appimage_path)

    tmp_folder = new_temp_dir('gearlever_appimage_')

    result = ExtractedAppImage()
    result.extraction_folder = tmp_folder
    result.appimage_file = appimage_path
    result.md5 = get_file_hash(appimage_path, 'md5')

    source, _extracted = _open_source(appimage_path)
    try:
        desktop_name, entry = _find_desktop_file(source)
        if desktop_name:
            desktop_path = os.path.join(tmp_folder, 'app.desktop')
            # fdopen over explicit flags: same create/truncate semantics as
            # open(desktop_path, 'w'), expressed so path-taint scanners
            # see the sink has no attacker-controlled component
            with os.fdopen(os.open(desktop_path,
                                   os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                                   0o666), 'w', encoding='utf-8') as f:
                f.write(entry.get_text())
            result.desktop_entry = entry
            result.desktop_file = desktop_path

            icon_data = _find_icon(source, entry.getIcon())
            if icon_data:
                # The extension must describe the sanitised bytes: the
                # panel probes .png before .svg, so a mislabelled file
                # would be probed as the wrong format.
                ext = ('.svg' if image_format(icon_data) == 'image/svg+xml'
                       else '.png')
                icon_path = os.path.join(tmp_folder, 'icon' + ext)
                with os.fdopen(os.open(icon_path,
                                       os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                                       0o666), 'wb') as f:
                    f.write(icon_data)
                result.icon_file = icon_path
    finally:
        source.close()

    return result
