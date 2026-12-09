# test_sync_cli.py — end-to-end CLI tests for --sync.
#
# The sync is the work the shell runs on every start — and after every
# folder change: scan the managed folder, integrate every missing AppImage
# in place, verify every plugin-owned entry's icon against its AppImage,
# and rewrite every installed menu entry's Name to match the
# include_version_in_menu setting. These tests pin the contract end to end:
# the doc shape, the in-place guarantee, the already-integrated skip, the
# per-file failure reporting, the icon pass and the name refresh.
#
# Skipped cleanly when the real fixture is unavailable.

import json
import os
import shutil
from pathlib import Path

from helpers import FakeXDGTestCase, download_fixture


def _last_json(out):
    """The result document of a --json run: the last stdout line.
    A --json sync/clean-menu also emits progress documents ahead of it,
    so callers read the last line, never the whole stream."""
    return json.loads(out.splitlines()[-1])


def _read_fixture_icon(fixture):
    """The icon bytes the fixture ships, via the backend's own extractor."""
    from appetizer.extractor import read_icon_in_place
    return read_icon_in_place(fixture)


SENTINEL_REL = os.path.join('io.github.jeffsauer.appetizer',
                            'first-run-integrated.json')


class SyncCliTests(FakeXDGTestCase):
    def setUp(self):
        super().setUp()
        fixture = download_fixture()
        if fixture is None:
            self.skipTest('fixture download unavailable')
        self.fixture = fixture

    # ------------------------------------------------------------ helpers

    def put_fixture(self, name='nvim.appimage'):
        os.makedirs(self.managed_dir, exist_ok=True)
        dest = os.path.join(self.managed_dir, name)
        shutil.copyfile(self.fixture, dest)
        return dest

    def sentinel_path(self):
        return os.path.join(self.state_home, SENTINEL_REL)

    def read_doc(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return _last_json(result.stdout)

    def run_sync(self):
        return self.run_cli('--sync', '--json')

    # ------------------------------------------------------------ tests

    def test_sync_integrates_in_place_and_rewrites_the_menu(self):
        source = self.put_fixture()
        before = Path(source).read_bytes()

        doc = self.read_doc(self.run_sync())

        self.assertEqual(doc['result'], 'done')
        self.assertNotIn('first_run', doc)
        self.assertEqual(doc['folder'], self.managed_dir)
        self.assertEqual(doc['summary']['total'], 1)
        self.assertEqual(doc['summary']['integrated'], 1)
        self.assertEqual(doc['summary']['skipped'], 0)
        self.assertEqual(doc['summary']['failed'], 0)
        self.assertEqual(len(doc['integrated']), 1)
        self.assertEqual(doc['integrated'][0]['file_path'], source)
        self.assertEqual(doc['integrated'][0]['name'], 'Neovim')

        # the file kept its own path and bytes — no copy, no move, no delete
        self.assertTrue(os.path.isfile(source))
        self.assertEqual(Path(source).read_bytes(), before)

        # only the .desktop, the icon and the apps.ini record are written
        desktop = doc['integrated'][0]['desktop_file_path']
        self.assertTrue(os.path.isfile(desktop))
        self.assertEqual(os.path.dirname(desktop), self.applications_dir)
        icon = os.path.join(self.managed_dir, '.icons', 'neovim.png')
        self.assertTrue(os.path.isfile(icon))
        with open(desktop) as f:
            self.assertIn(source, f.read())

        # the menu-name refresh rides the document
        self.assertIn('names', doc)
        self.assertEqual(doc['names']['refreshed'], 0)

        # no sentinel exists — the design is per-start, never stamped
        self.assertFalse(os.path.isfile(self.sentinel_path()))

    def test_progress_documents_precede_the_result(self):
        self.put_fixture()
        proc = self.run_cli('--sync', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        docs = [json.loads(line) for line in proc.stdout.splitlines()
                if line.strip()]
        progress = [d for d in docs if d.get('event') == 'progress']
        phases = [d['phase'] for d in progress]
        self.assertEqual(phases[0], 'integrating')
        self.assertEqual(phases[-2:], ['verifying-icons', 'refreshing-names'])
        integrating = [d for d in progress if d['phase'] == 'integrating']
        self.assertEqual(len(integrating), 1)
        self.assertEqual(integrating[0]['name'], 'Neovim')
        # icon verification and name refresh stream one line per entry,
        # naming the app each phase is working on
        icon_lines = [d for d in progress if d['phase'] == 'verifying-icons']
        name_lines = [d for d in progress if d['phase'] == 'refreshing-names']
        self.assertEqual([d['name'] for d in icon_lines], ['Neovim'])
        self.assertEqual([d['name'] for d in name_lines], ['Neovim'])
        for doc in docs:
            self.assertEqual(doc['schema_version'], 1)
        # the result document is unchanged and still last
        self.assertNotIn('event', docs[-1])
        self.assertEqual(docs[-1]['result'], 'done')

    def test_plain_sync_run_emits_no_progress_documents(self):
        self.put_fixture()
        proc = self.run_cli('--sync')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for line in proc.stdout.splitlines():
            self.assertFalse(line.startswith('{'))

    def test_second_run_re_scans_and_skips_the_landed_files(self):
        source = self.put_fixture()
        before = Path(source).read_bytes()

        doc1 = self.read_doc(self.run_sync())
        self.assertEqual(doc1['summary']['integrated'], 1)
        desktop_count = len([f for f in os.listdir(self.applications_dir)
                             if f.endswith('.desktop')])

        doc2 = self.read_doc(self.run_sync())

        self.assertEqual(doc2['result'], 'done')
        self.assertEqual(doc2['summary']['total'], 1)
        self.assertEqual(doc2['summary']['integrated'], 0)
        self.assertEqual(doc2['summary']['skipped'], 1)
        self.assertEqual(doc2['already_integrated'][0]['file_path'], source)
        # nothing was re-written, re-integrated or moved
        self.assertEqual(Path(source).read_bytes(), before)
        self.assertEqual(len([f for f in os.listdir(self.applications_dir)
                              if f.endswith('.desktop')]), desktop_count)

    def test_already_integrated_file_is_skipped(self):
        source = self.put_fixture()
        before = Path(source).read_bytes()
        # an already-integrated fake app in the same folder
        self.install_fake_app('fakeapp', 'Fake App')

        doc = self.read_doc(self.run_sync())

        self.assertEqual(doc['result'], 'done')
        self.assertEqual(doc['summary']['total'], 2)
        self.assertEqual(doc['summary']['integrated'], 1)
        self.assertEqual(doc['summary']['skipped'], 1)
        self.assertEqual(doc['summary']['failed'], 0)
        self.assertEqual(doc['already_integrated'][0]['name'], 'Fake App')
        self.assertEqual(doc['integrated'][0]['file_path'], source)
        self.assertEqual(Path(source).read_bytes(), before)

    def test_broken_file_reports_a_failure(self):
        source = self.put_fixture()
        before = Path(source).read_bytes()
        os.makedirs(self.managed_dir, exist_ok=True)
        broken = os.path.join(self.managed_dir, 'broken.appimage')
        Path(broken).write_bytes(b'not an appimage at all')

        doc = self.read_doc(self.run_sync())

        self.assertEqual(doc['result'], 'done')
        self.assertEqual(doc['summary']['integrated'], 1)
        self.assertEqual(doc['summary']['failed'], 1)
        self.assertEqual(len(doc['failed']), 1)
        self.assertEqual(doc['failed'][0]['file_path'], broken)
        self.assertIn('magic bytes', doc['failed'][0]['error'])
        # the healthy file was still integrated, the broken one untouched
        self.assertEqual(Path(source).read_bytes(), before)
        self.assertEqual(Path(broken).read_bytes(),
                         b'not an appimage at all')

    def test_missing_folder_is_a_clean_empty_scan_and_re_runs_next_time(self):
        doc = self.read_doc(self.run_sync())

        self.assertEqual(doc['result'], 'done')
        self.assertEqual(doc['summary']['total'], 0)
        self.assertEqual(doc['summary']['integrated'], 0)
        # nothing to stamp — a missing folder is a clean, cheap scan
        self.assertFalse(os.path.isfile(self.sentinel_path()))

        # a second run is the same scan, not a no-op
        doc2 = self.read_doc(self.run_sync())
        self.assertEqual(doc2['result'], 'done')
        self.assertEqual(doc2['summary']['total'], 0)

    def test_empty_folder_is_a_clean_empty_scan(self):
        os.makedirs(self.managed_dir, exist_ok=True)

        doc = self.read_doc(self.run_sync())

        self.assertEqual(doc['result'], 'done')
        self.assertEqual(doc['summary']['total'], 0)
        self.assertFalse(os.path.isfile(self.sentinel_path()))

    def test_all_broken_scan_reports_failures_and_keeps_going(self):
        os.makedirs(self.managed_dir, exist_ok=True)
        broken = os.path.join(self.managed_dir, 'broken.appimage')
        Path(broken).write_bytes(b'not an appimage at all')

        doc = self.read_doc(self.run_sync())

        self.assertEqual(doc['result'], 'done')
        self.assertEqual(doc['summary']['total'], 1)
        self.assertEqual(doc['summary']['integrated'], 0)
        self.assertEqual(doc['summary']['failed'], 1)
        self.assertFalse(os.path.isfile(self.sentinel_path()))

    def test_file_appearing_after_an_empty_scan_gets_integrated(self):
        os.makedirs(self.managed_dir, exist_ok=True)

        doc1 = self.read_doc(self.run_sync())
        self.assertEqual(doc1['summary']['total'], 0)

        source = self.put_fixture()
        doc2 = self.read_doc(self.run_sync())

        self.assertEqual(doc2['result'], 'done')
        self.assertEqual(doc2['summary']['integrated'], 1)
        self.assertEqual(doc2['integrated'][0]['file_path'], source)

    def test_sync_removes_a_stale_first_run_sentinel(self):
        os.makedirs(os.path.dirname(self.sentinel_path()), exist_ok=True)
        with open(self.sentinel_path(), 'w') as f:
            f.write(json.dumps({'v': 1, 'at': 1234567890.0}))
        self.assertTrue(os.path.isfile(self.sentinel_path()))

        doc = self.read_doc(self.run_sync())
        self.assertEqual(doc['result'], 'done')
        self.assertFalse(os.path.isfile(self.sentinel_path()))

    def test_sync_rewrites_names_to_match_the_version_setting(self):
        # a hand-placed entry with a known version (no apps.ini record),
        # written the way the icon tests do
        from appetizer.desktop_entry import DesktopEntry
        os.makedirs(self.managed_dir, exist_ok=True)
        appimage = os.path.join(self.managed_dir, 'fakeapp.appimage')
        Path(appimage).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        os.chmod(appimage, 0o755)
        desktop = os.path.join(self.applications_dir, 'fakeapp.desktop')
        os.makedirs(self.applications_dir, exist_ok=True)
        Path(desktop).write_text(f'''[Desktop Entry]
Name=Fake App
Exec=env DESKTOPINTEGRATION=1 {appimage}
TryExec={appimage}
Type=Application
Terminal=false
X-AppImage-Version=9.9
''')

        def _name():
            return DesktopEntry(path=desktop).getName()

        doc = self.read_doc(self.run_sync())
        self.assertEqual(doc['result'], 'done')
        # default setting: no suffix
        self.assertEqual(_name(), 'Fake App')

        # flip the setting on: the sync rewrites the entry
        self._write_include_version(True)
        doc = self.read_doc(self.run_sync())
        self.assertEqual(doc['names']['refreshed'], 1)
        self.assertEqual(_name(), 'Fake App (9.9)')

        # flip it off: the suffix is stripped
        self._write_include_version(False)
        doc = self.read_doc(self.run_sync())
        self.assertEqual(doc['names']['refreshed'], 1)
        self.assertEqual(_name(), 'Fake App')

    # helpers --------------------------------------------------------------

    def _write_include_version(self, flag):
        config_dir = os.path.join(self.config_home,
                                  'io.github.jeffsauer.appetizer')
        os.makedirs(config_dir, exist_ok=True)
        with open(os.path.join(config_dir, 'settings.json'), 'w') as f:
            json.dump({'include_version_in_menu': flag}, f)


class SyncIconVerificationTests(FakeXDGTestCase):
    """The sync's automatic icon verification.

    The sync is the work the shell runs on every start; after it finishes,
    every plugin-owned entry is verified against its AppImage exactly the
    way --clean-menu does it — a missing or refused icon is restored and
    the .desktop entry re-pointed, without any user action.
    """

    def setUp(self):
        super().setUp()
        fixture = download_fixture()
        if fixture is None:
            self.skipTest('fixture download unavailable')
        self.fixture = fixture

    # helpers -------------------------------------------------------------

    def put_fixture(self, name='nvim.appimage'):
        os.makedirs(self.managed_dir, exist_ok=True)
        dest = os.path.join(self.managed_dir, name)
        shutil.copyfile(self.fixture, dest)
        return dest

    def read_doc(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return _last_json(result.stdout)

    def run_sync(self):
        return self.run_cli('--sync', '--json')

    def _hand_placed(self, desktop_name='handplaced', app_name='Hand Placed',
                     icon_present=True):
        """A hand-placed AppImage: no apps.ini record, .desktop written
        by hand, the AppImage copied into the managed folder. The icon is
        left missing unless `icon_present`."""
        import shutil
        os.makedirs(self.managed_dir, exist_ok=True)
        appimage = os.path.join(self.managed_dir, desktop_name + '.appimage')
        shutil.copyfile(self.fixture, appimage)
        os.chmod(appimage, 0o755)
        icon = os.path.join(self.managed_dir, '.icons',
                            desktop_name + '.png')
        desktop = os.path.join(self.applications_dir,
                               desktop_name + '.desktop')
        os.makedirs(self.applications_dir, exist_ok=True)
        Path(desktop).write_text(f'''[Desktop Entry]
Name={app_name}
Exec=env DESKTOPINTEGRATION=1 {appimage}
TryExec={appimage}
Icon={icon}
Type=Application
Terminal=false
''')
        if icon_present:
            os.makedirs(os.path.dirname(icon), exist_ok=True)
            with open(icon, 'wb') as f:
                f.write(_read_fixture_icon(self.fixture))
        return appimage, desktop, icon

    def _verdict_for(self, doc, stem):
        for v in doc['icons']:
            if v['stem'] == stem:
                return v
        self.fail(f'no icon verdict for {stem}: {doc["icons"]!r}')

    def test_sync_restores_a_hand_placed_entry_missing_its_icon(self):
        appimage, desktop, icon = self._hand_placed(icon_present=False)
        appimage_bytes_before = Path(appimage).read_bytes()

        doc = self.read_doc(self.run_sync())

        self.assertEqual(doc['result'], 'done')
        # the hand-placed file is skipped as already-integrated (it has a
        # .desktop backing it), yet its icon is restored
        self.assertEqual(doc['summary']['integrated'], 0)
        self.assertEqual(doc['summary']['skipped'], 1)
        verdict = self._verdict_for(doc, 'handplaced')
        self.assertEqual(verdict['verdict'], 'restored')
        self.assertTrue(os.path.isfile(icon))
        # the icon is the fixture's, not a fabricated file
        with open(icon, 'rb') as f:
            self.assertEqual(f.read(4), b'\x89PNG')
        # the AppImage is untouched
        self.assertEqual(Path(appimage).read_bytes(), appimage_bytes_before)
        # the .desktop was not re-written (it already pointed at the
        # restored icon)
        with open(desktop) as f:
            self.assertIn(f'Icon={icon}', f.read())
        # no apps.ini record is created for the hand-placed entry
        from appetizer import ini_config
        records = [rec for _s, rec in ini_config.Config.iter_app_records()]
        self.assertEqual(records, [])

    def test_plain_mode_prints_the_icons_line(self):
        # the plain (non-json) sync prints the one-line icon summary —
        # the same shape --clean-menu prints — after the failed-file lines
        appimage, desktop, icon = self._hand_placed(icon_present=False)

        result = self.run_cli('--sync')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('icons: Restored 1 icon from its AppImage.',
                      result.stdout)

    def test_plain_mode_prints_the_names_line(self):
        source = self.put_fixture()
        self.read_doc(self.run_sync())
        # default setting: nothing rewrites, the line still prints
        result = self.run_cli('--sync')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('names:', result.stdout)

    def test_fresh_integration_carries_the_icons_key(self):
        source = self.put_fixture()

        doc = self.read_doc(self.run_sync())

        self.assertEqual(doc['result'], 'done')
        self.assertEqual(doc['summary']['integrated'], 1)
        self.assertIn('icons', doc)
        verdict = self._verdict_for(doc, 'neovim')
        self.assertEqual(verdict['verdict'], 'present')
        self.assertEqual(verdict['icon_file'],
                         os.path.join(self.managed_dir, '.icons',
                                      'neovim.png'))

    def test_second_run_still_verifies_icons(self):
        source = self.put_fixture()
        doc1 = self.read_doc(self.run_sync())
        self.assertEqual(doc1['summary']['integrated'], 1)

        doc = self.read_doc(self.run_sync())

        # a second run integrates nothing but still runs the icon pass
        self.assertEqual(doc['result'], 'done')
        self.assertEqual(doc['summary']['integrated'], 0)
        self.assertEqual(doc['summary']['skipped'], 1)
        verdict = self._verdict_for(doc, 'neovim')
        self.assertEqual(verdict['verdict'], 'present')


if __name__ == '__main__':
    import unittest
    unittest.main()
