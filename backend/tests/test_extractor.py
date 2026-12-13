# test_extractor.py — extraction hardening tests: icon-name
# sanitization, in-place VFS extraction, extraction quotas. Hermetic.
#
# Derived from GearLever (c) mijorus, GPL-3.0. Test suite written for
# this plugin; integration behaviour verified against GearLever upstream.

import os
import tempfile
import unittest
from unittest import mock

import helpers  # noqa: F401  — puts backend/ on sys.path (as the other suites do)
from appetizer import extractor
from appetizer.squashfs import SquashfsError

# A real 1x1 8-bit RGB PNG (IHDR/IDAT/IEND only, no ancillary chunk), so
# _find_icon's sanitiser accepts it and returns it byte-identically: the
# rebuild keeps those chunks verbatim and re-compresses nothing.
PNG = (b'\x89PNG\r\n\x1a\n'
       b'\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02'
       b'\x00\x00\x00\x90wS\xde'
       b'\x00\x00\x00\x0cIDATx\xdac```\x00\x00\x00\x04\x00\x01\xc8\xea\xeb\xf9'
       b'\x00\x00\x00\x00IEND\xaeB`\x82')


class SafeIconBaseTests(unittest.TestCase):
    """The desktop entry's Icon value is untrusted; only a strict shape
    produces name-based candidates."""

    def test_plain_names_accepted(self):
        self.assertEqual(extractor._safe_icon_base('Foo'), 'Foo')
        self.assertEqual(extractor._safe_icon_base('org.example.App'),
                         'org.example.App')
        self.assertEqual(extractor._safe_icon_base('app_name-2.5'),
                         'app_name-2.5')

    def test_extension_stripped_before_check(self):
        self.assertEqual(extractor._safe_icon_base('foo.png'), 'foo')
        self.assertEqual(extractor._safe_icon_base('foo.svg'), 'foo')

    def test_traversal_and_absolute_names_rejected(self):
        for name in ('../../etc/passwd.png', '/abs/x.png', 'a/b.png',
                     '..png', '.png', '.hidden.png', 'foo/..',
                     '..', '.', '', 'foo\\bar.png'):
            self.assertEqual(extractor._safe_icon_base(name), '',
                             f'{name!r} must produce no candidates')

    def test_dots_only_names_rejected(self):
        self.assertEqual(extractor._safe_icon_base('..png'), '')


class _FakeSource:
    """Records every path handed to exists()/read() so tests can assert
    no unsafe candidate is ever probed."""

    def __init__(self, files: dict = None, symlinks: dict = None):
        self.files = files or {}          # path -> bytes
        self.symlinks = symlinks or {}    # path -> target
        self.probed = []

    def root_entries(self):
        return iter([])

    def is_symlink(self, path):
        return path in self.symlinks

    def resolve_symlink(self, path):
        return self.symlinks.get(path, '')

    def exists(self, path):
        self.probed.append(path)
        return path in self.files or path in self.symlinks

    def read(self, path, max_size=None):
        self.probed.append(path)
        return self.files.get(path)


class FindIconTests(unittest.TestCase):
    def test_unsafe_icon_name_probes_nothing_name_based(self):
        source = _FakeSource({'/.DirIcon': b'not-an-image'})
        # image_format() on the .DirIcon body: text/plain candidate path
        data = extractor._find_icon(source, '../../etc/passwd.png')
        self.assertIsNone(data)
        for probed in source.probed:
            self.assertFalse('..' in probed or probed.startswith('/etc'),
                             f'unsafe candidate probed: {probed}')

    def test_diricon_text_path_with_traversal_rejected(self):
        # .DirIcon as a text file holding a path with '..' components:
        # the path must never even be probed
        source = _FakeSource({'/.DirIcon': b'../../etc/evil.png'})
        data = extractor._find_icon(source, '')
        self.assertIsNone(data)
        for probed in source.probed:
            self.assertNotIn('..', probed.split('/'))

    def test_diricon_text_path_inside_image_accepted(self):
        source = _FakeSource({
            '/.DirIcon': b'share/icons/app.png',
            '/share/icons/app.png': PNG,
        })
        data = extractor._find_icon(source, '')
        self.assertEqual(data, PNG)
        self.assertIn('/share/icons/app.png', source.probed)

    def test_find_icon_follows_inroot_symlinked_root_icon(self):
        # a root-level icon that is a symlink inside the image (the
        # common /icon.png -> usr/share/icons/app.png layout) must be
        # found — reads never go *through* a final symlink, so the
        # candidate is resolved first (containment enforced inside
        # resolve_symlink)
        source = _FakeSource(
            {'/usr/share/icons/app.png': PNG},
            {'/icon.png': '/usr/share/icons/app.png'})
        self.assertEqual(extractor._find_icon(source, 'icon'), PNG)


class SuperblockQuotaTests(unittest.TestCase):
    """The extraction quota preflight reads the squashfs superblock
    (binary metadata, immune to entry-name injection) and any image that
    cannot be quota-checked is refused outright. The stdlib reader is the
    only extraction method — there is no external fallback, so a stdlib
    failure is a hard refusal, not a fallback trigger."""

    def test_quota_enforcement_raises(self):
        with self.assertRaisesRegex(SquashfsError, 'quota'):
            extractor._enforce_quotas(extractor.MAX_EXTRACT_FILES + 1, 0)
        with self.assertRaisesRegex(SquashfsError, 'quota'):
            extractor._enforce_quotas(0, extractor.MAX_EXTRACT_BYTES + 1)
        # no raise within the bounds
        extractor._enforce_quotas(1, 1)

    def _garbage_appimage(self) -> str:
        """A file that fails the stdlib squashfs reader."""
        fd, path = tempfile.mkstemp(prefix='garbage-', suffix='.appimage')
        with os.fdopen(fd, 'wb') as f:
            f.write(b'\x00' * 64)
        self.addCleanup(os.unlink, path)
        return path

    def test_vfs_failure_refuses_instead_of_external_extraction(self):
        # fail closed: the stdlib reader failing is a hard refusal — the
        # image must never be handed to an unbounded external writer
        path = self._garbage_appimage()
        with mock.patch.object(extractor, '_superblock_quota',
                               return_value=(3, 1000)), \
                mock.patch.object(extractor.elf, 'get_squashfs_offset',
                                  return_value=0), \
                mock.patch.object(extractor, '_VfsSource',
                                  side_effect=SquashfsError('stdlib failed')):
            with self.assertRaisesRegex(SquashfsError,
                                         'Could not extract'):
                extractor._open_source(path)

    def test_unreadable_superblock_refuses_extraction(self):
        # fail closed: a superblock we cannot read means the image cannot
        # be quota-checked
        path = self._garbage_appimage()
        reader = mock.Mock(side_effect=SquashfsError('bad magic'))
        with mock.patch.object(extractor.elf, 'get_squashfs_offset',
                               return_value=0), \
                mock.patch.object(extractor, 'SquashfsReader', reader):
            with self.assertRaisesRegex(SquashfsError, 'superblock'):
                extractor._open_source(path)

    def test_non_elf_refuses(self):
        # the offset lookup fails on real (unmocked) garbage: the
        # total-failure verdict fires
        path = self._garbage_appimage()
        with self.assertRaisesRegex(SquashfsError, 'Could not extract'):
            extractor._open_source(path)

    def test_superblock_quota_exceeded_refuses_extraction(self):
        path = self._garbage_appimage()
        with mock.patch.object(extractor, '_superblock_quota',
                               return_value=(3, extractor.MAX_EXTRACT_BYTES + 1)), \
                mock.patch.object(extractor.elf, 'get_squashfs_offset',
                                  return_value=0):
            with self.assertRaisesRegex(SquashfsError, 'quota'):
                extractor._open_source(path)

    def test_vfs_path_gated_by_superblock_quota(self):
        # the stdlib VFS reader used to return BEFORE the quota
        # preflight — every path now passes the same gate first
        path = self._garbage_appimage()
        vfs = mock.Mock()
        with mock.patch.object(extractor, '_superblock_quota',
                               return_value=(extractor.MAX_EXTRACT_FILES + 1,
                                             0)), \
                mock.patch.object(extractor, '_VfsSource', vfs), \
                mock.patch.object(extractor.elf, 'get_squashfs_offset',
                                  return_value=0):
            with self.assertRaisesRegex(SquashfsError, 'quota'):
                extractor._open_source(path)
        vfs.assert_not_called()

    def test_vfs_path_succeeds(self):
        path = self._garbage_appimage()
        vfs = mock.Mock()
        with mock.patch.object(extractor, '_superblock_quota',
                               return_value=(3, 1000)), \
                mock.patch.object(extractor, '_VfsSource', return_value=vfs), \
                mock.patch.object(extractor.elf, 'get_squashfs_offset',
                                  return_value=0):
            source, tmp_folder = extractor._open_source(path)
        self.assertIs(source, vfs)
        self.assertIsNone(tmp_folder)


if __name__ == '__main__':
    unittest.main()


class FindDesktopFileTests(unittest.TestCase):
    """Root-level entries stay authoritative; the /usr/share/applications/
    fallback fires only when no root entry parses."""

    class _Source(_FakeSource):
        def __init__(self, files=None, symlinks=None, fallback=None):
            super().__init__(files, symlinks)
            self.fallback = fallback or {}  # path -> bytes, under /usr/share/applications

        def root_entries(self):
            return iter(sorted(p.lstrip('/') for p in self.files
                              if '/' not in p.lstrip('/')))

        def list_dir(self, path):
            if path != '/usr/share/applications':
                return []
            return [p.split('/')[-1] for p in self.fallback]

        def read(self, path, max_size=None):
            self.probed.append(path)
            if path.startswith('/usr/share/applications/'):
                return self.fallback.get(path)
            return self.files.get(path)

    def _root_image(self):
        return self._Source(files={
            '/good.desktop': ('[Desktop Entry]\nName=Good\n'
                              'Type=Application\n').encode(),
        })

    def test_root_entry_wins_over_fallback(self):
        src = self._Source(
            files={'/good.desktop': ('[Desktop Entry]\nName=Root\n'
                                     'Type=Application\n').encode()},
            fallback={'/usr/share/applications/fallback.desktop':
                      ('[Desktop Entry]\nName=Fallback\n'
                       'Type=Application\n').encode()})
        name, entry = extractor._find_desktop_file(src)
        self.assertEqual(entry.getName(), 'Root')

    def test_fallback_used_when_root_is_broken(self):
        src = self._Source(
            files={'/broken.desktop': b''},
            fallback={'/usr/share/applications/HelixNotes.desktop':
                      ('[Desktop Entry]\nName=HelixNotes\n'
                       'Type=Application\n').encode()})
        name, entry = extractor._find_desktop_file(src)
        self.assertEqual(entry.getName(), 'HelixNotes')
        self.assertEqual(name, 'HelixNotes.desktop')

    def test_no_root_no_fallback_returns_nothing(self):
        src = self._Source(files={'/broken.desktop': b''})
        name, entry = extractor._find_desktop_file(src)
        self.assertIsNone(name)
        self.assertIsNone(entry)

    def test_fallback_skips_unparseable_entries(self):
        src = self._Source(
            fallback={
                '/usr/share/applications/a-bad.desktop': b'not a desktop\n',
                '/usr/share/applications/b-good.desktop':
                    ('[Desktop Entry]\nName=Good\nType=Application\n'
                     ).encode(),
            })
        name, entry = extractor._find_desktop_file(src)
        self.assertEqual(entry.getName(), 'Good')
        self.assertEqual(name, 'b-good.desktop')

    def test_fallback_picks_first_sorted_parseable(self):
        src = self._Source(
            fallback={
                '/usr/share/applications/aaa-good.desktop':
                    ('[Desktop Entry]\nName=Aaa\nType=Application\n'
                     ).encode(),
                '/usr/share/applications/bbb-good.desktop':
                    ('[Desktop Entry]\nName=Bbb\nType=Application\n'
                     ).encode(),
            })
        name, entry = extractor._find_desktop_file(src)
        self.assertEqual(entry.getName(), 'Aaa')

    def test_root_entry_returned_with_name_not_fallback_path(self):
        src = self._Source(
            files={'/good.desktop': ('[Desktop Entry]\nName=Root\n'
                                     'Type=Application\n').encode()},
            fallback={'/usr/share/applications/fallback.desktop':
                      ('[Desktop Entry]\nName=Fallback\n'
                       'Type=Application\n').encode()})
        name, entry = extractor._find_desktop_file(src)
        self.assertEqual(name, 'good.desktop')

    def test_root_symlink_winner_is_used_even_when_fallback_also_parses(self):
        # A root symlink is read through the same file-read path; only a
        # parseable root entry wins regardless of the fallback.
        src = self._Source(
            files={'/real.desktop': ('[Desktop Entry]\nName=Real\n'
                                     'Type=Application\n').encode()},
            symlinks={'/real.desktop': '/usr/share/applications/x.desktop'},
            fallback={'/usr/share/applications/x.desktop':
                      ('[Desktop Entry]\nName=X\nType=Application\n'
                       ).encode()})
        # Simulate a root-level symlink whose target is the fallback file.
        src.files['/real.desktop'] = ('[Desktop Entry]\nName=Real\n'
                                      'Type=Application\n').encode()
        name, entry = extractor._find_desktop_file(src)
        self.assertEqual(entry.getName(), 'Real')
