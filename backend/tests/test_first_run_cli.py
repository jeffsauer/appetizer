# test_first_run_cli.py — end-to-end CLI tests for --first-run-integrate.
#
# Derived from GearLever (c) mijorus, GPL-3.0. Test suite written for
# this plugin.
#
# The first-run scan is the integration the shell runs once at login: a
# file in the managed folder keeps its own path and bytes and only its
# .desktop entry, icon and apps.ini record are written. These tests pin
# the contract end to end: the doc shape, the sentinel semantics, the
# in-place guarantee, the already-integrated skip and the per-file
# failure reporting.
#
# Skipped cleanly when the real fixture is unavailable.

import json
import os
import shutil
from pathlib import Path

from helpers import FakeXDGTestCase, download_fixture

STATE_REL = os.path.join('io.github.jeffsauer.appimage-bar-widget',
                         'first-run-integrated.json')


class FirstRunCliTests(FakeXDGTestCase):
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
        return os.path.join(self.state_home, STATE_REL)

    def read_doc(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def run_scan(self):
        return self.run_cli('--first-run-integrate', '--json')

    # ------------------------------------------------------------ tests

    def test_first_run_integrates_in_place_and_stamps_the_sentinel(self):
        source = self.put_fixture()
        before = Path(source).read_bytes()

        doc = self.read_doc(self.run_scan())

        self.assertEqual(doc['result'], 'done')
        self.assertTrue(doc['first_run'])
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

        sentinel = self.sentinel_path()
        self.assertTrue(os.path.isfile(sentinel))
        with open(sentinel) as f:
            stamp = json.load(f)
        self.assertEqual(stamp['v'], 1)
        self.assertIsInstance(stamp['at'], (int, float))

    def test_second_run_is_a_no_op(self):
        source = self.put_fixture()
        before = Path(source).read_bytes()

        doc1 = self.read_doc(self.run_scan())
        self.assertEqual(doc1['result'], 'done')
        desktop_count = len([f for f in os.listdir(self.applications_dir)
                             if f.endswith('.desktop')])

        doc2 = self.read_doc(self.run_scan())

        self.assertEqual(doc2['result'], 'skipped')
        self.assertFalse(doc2['first_run'])
        self.assertEqual(doc2['folder'], self.managed_dir)
        self.assertEqual(doc2['summary'], {'total': 0, 'integrated': 0,
                                            'skipped': 0, 'failed': 0})
        # nothing was re-written, re-integrated or moved
        self.assertEqual(Path(source).read_bytes(), before)
        self.assertEqual(len([f for f in os.listdir(self.applications_dir)
                              if f.endswith('.desktop')]), desktop_count)

    def test_already_integrated_file_is_skipped(self):
        source = self.put_fixture()
        before = Path(source).read_bytes()
        # an already-integrated fake app in the same folder
        self.install_fake_app('fakeapp', 'Fake App')

        doc = self.read_doc(self.run_scan())

        self.assertEqual(doc['result'], 'done')
        self.assertEqual(doc['summary']['total'], 2)
        self.assertEqual(doc['summary']['integrated'], 1)
        self.assertEqual(doc['summary']['skipped'], 1)
        self.assertEqual(doc['summary']['failed'], 0)
        self.assertEqual(doc['already_integrated'][0]['name'], 'Fake App')
        self.assertEqual(doc['integrated'][0]['file_path'], source)
        self.assertEqual(Path(source).read_bytes(), before)

    def test_broken_file_reports_a_failure_and_still_stamps(self):
        source = self.put_fixture()
        before = Path(source).read_bytes()
        os.makedirs(self.managed_dir, exist_ok=True)
        broken = os.path.join(self.managed_dir, 'broken.appimage')
        Path(broken).write_bytes(b'not an appimage at all')

        doc = self.read_doc(self.run_scan())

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
        self.assertTrue(os.path.isfile(self.sentinel_path()))

    def test_missing_folder_is_a_clean_empty_scan_that_re_runs_next_start(self):
        doc = self.read_doc(self.run_scan())

        self.assertEqual(doc['result'], 'done')
        self.assertTrue(doc['first_run'])
        self.assertEqual(doc['summary']['total'], 0)
        self.assertEqual(doc['summary']['integrated'], 0)
        # no sentinel: the next start must be able to integrate late files
        self.assertFalse(os.path.isfile(self.sentinel_path()))

        # and a second run is a first run again, not a "skipped"
        doc2 = self.read_doc(self.run_scan())
        self.assertEqual(doc2['result'], 'done')
        self.assertTrue(doc2['first_run'])
        self.assertEqual(doc2['summary']['total'], 0)

    def test_empty_folder_is_a_clean_empty_scan_that_re_runs_next_start(self):
        os.makedirs(self.managed_dir, exist_ok=True)

        doc = self.read_doc(self.run_scan())

        self.assertEqual(doc['result'], 'done')
        self.assertEqual(doc['summary']['total'], 0)
        self.assertFalse(os.path.isfile(self.sentinel_path()))

    def test_all_broken_scan_still_stamps_the_sentinel(self):
        os.makedirs(self.managed_dir, exist_ok=True)
        broken = os.path.join(self.managed_dir, 'broken.appimage')
        Path(broken).write_bytes(b'not an appimage at all')

        doc = self.read_doc(self.run_scan())

        self.assertEqual(doc['result'], 'done')
        self.assertEqual(doc['summary']['total'], 1)
        self.assertEqual(doc['summary']['integrated'], 0)
        self.assertEqual(doc['summary']['failed'], 1)
        self.assertTrue(os.path.isfile(self.sentinel_path()))

    def test_file_appearing_after_an_empty_scan_gets_integrated(self):
        os.makedirs(self.managed_dir, exist_ok=True)

        doc1 = self.read_doc(self.run_scan())
        self.assertEqual(doc1['summary']['total'], 0)
        self.assertFalse(os.path.isfile(self.sentinel_path()))

        source = self.put_fixture()
        doc2 = self.read_doc(self.run_scan())

        self.assertEqual(doc2['result'], 'done')
        self.assertTrue(doc2['first_run'])
        self.assertEqual(doc2['summary']['integrated'], 1)
        self.assertEqual(doc2['integrated'][0]['file_path'], source)


if __name__ == '__main__':
    import unittest
    unittest.main()
