# test_dwarfs_integrate.py — the DwarFS (u-runtime) initial-integrate path.
#
# A DwarFS AppImage carries a DWARFS payload instead of SquashFS at the
# section-header-table offset, so the squashfs-only readers cannot parse
# it. The integrate path must still work: a minimal .desktop entry is
# synthesized from the file name, nothing inside the image is executed or
# extracted, and no version is invented. The update path's payload replace
# is pinned by test_cli_update.py's DwarFS tests; this file pins the
# initial-integrate and startup-sync paths.
#
# Hermetic: no network, no image execution, no external extractor.

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import FakeXDGTestCase, make_minimal_elf


def _last_json(out):
    """The result document of a --json run: the last stdout line.
    A --json sync also emits progress documents ahead of it, so callers
    read the last line, never the whole stream."""
    return json.loads(out.splitlines()[-1])

from cli_support import InProcessCliMixin

from appetizer import cli, extractor
from appetizer.provider_types import AppImageUpdateLogic
from appetizer.desktop_entry import DesktopEntry


def _write_dwarfs_appimage(path, extra=b'payload'):
    """A minimal ELF AppImage whose payload at the section-header-table
    offset is a DwarFS header (major version 2) — the shape the upstream
    PR pins in its own tests."""
    header = make_minimal_elf(e_shoff=0x40, e_shentsize=64, e_shnum=1)
    body = header + bytes(64) + b'DWARFS\x02\x05' + extra
    Path(path).write_bytes(body)
    os.chmod(path, 0o755)
    return body


def _no_image_exec(image_hint):
    """A Popen stand-in: the image must never be executed. Any other
    plugin-owned subprocess (update-desktop-database) runs normally."""
    real_popen = subprocess.Popen

    def _guard(args, *popen_args, **popen_kwargs):
        argv = args[0] if args else (popen_kwargs.get('args') or [])
        if isinstance(argv, str):
            argv = [argv]
        if any('.appimage' in str(a).lower() for a in argv):
            raise AssertionError('integrate must never execute the image')
        return real_popen(args, *popen_args, **popen_kwargs)

    return mock.patch.object(subprocess, 'Popen', side_effect=_guard)


class DwarFSSynthesisTests(unittest.TestCase):
    """load_appimage_metadata synthesizes a minimal, honest entry for a
    DwarFS image."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='dwarfs-synth-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = os.path.join(self.tmp, 'goverlay-2.0-x86_64.AppImage')
        self.body = _write_dwarfs_appimage(self.path)

    def _load_and_clean(self):
        result = extractor.load_appimage_metadata(self.path)
        self.addCleanup(extractor.remove_temp_dir,
                        result.extraction_folder)
        return result

    def test_synthesis_name_from_basename_minus_extension(self):
        result = self._load_and_clean()
        self.assertEqual(result.desktop_entry.getName(),
                         'goverlay-2.0-x86_64')

    def test_synthesis_exec_type_and_no_version_no_icon(self):
        result = self._load_and_clean()
        self.assertEqual(result.desktop_entry.getExec(), self.path)
        self.assertEqual(result.desktop_entry.get('Type'), 'Application')
        self.assertIsNone(result.desktop_entry.get('X-AppImage-Version'))
        self.assertIsNone(result.icon_file)

    def test_synthesis_desktop_file_is_written_and_parses_back(self):
        result = self._load_and_clean()
        self.assertTrue(os.path.isfile(result.desktop_file))
        text = Path(result.desktop_file).read_text()
        self.assertIn('[Desktop Entry]', text)
        self.assertIn('Name=goverlay-2.0-x86_64', text)
        self.assertIn(f'Exec={self.path}', text)
        reparsed = DesktopEntry(path=result.desktop_file)
        self.assertEqual(reparsed.getName(), 'goverlay-2.0-x86_64')

    def test_synthesis_md5_matches_the_source(self):
        import hashlib
        result = self._load_and_clean()
        self.assertEqual(result.md5, hashlib.md5(self.body).hexdigest())

    def test_synthesis_never_executes_the_image(self):
        with _no_image_exec(self.path):
            with mock.patch('os.execve',
                            side_effect=AssertionError(
                                'synthesis must never execute')):
                self._load_and_clean()

    def test_synthesis_leaves_the_image_bytes_untouched(self):
        before = Path(self.path).read_bytes()
        self._load_and_clean()
        self.assertEqual(Path(self.path).read_bytes(), before)

    def test_extension_stripping_is_case_insensitive(self):
        path = os.path.join(self.tmp, 'weird.APPIMAGE')
        _write_dwarfs_appimage(path)
        result = extractor.load_appimage_metadata(path)
        self.addCleanup(extractor.remove_temp_dir, result.extraction_folder)
        self.assertEqual(result.desktop_entry.getName(), 'weird')

    def test_non_appimage_suffix_is_kept(self):
        path = os.path.join(self.tmp, 'goverlay.2.0.x86_64-linux')
        _write_dwarfs_appimage(path)
        result = extractor.load_appimage_metadata(path)
        self.addCleanup(extractor.remove_temp_dir, result.extraction_folder)
        self.assertEqual(result.desktop_entry.getName(),
                         'goverlay.2.0.x86_64-linux')

    def test_synthesis_never_reads_the_image_body(self):
        before_size = os.stat(self.path).st_size
        result = self._load_and_clean()
        # only the synthesized desktop file lands in the temp folder
        self.assertEqual(os.listdir(result.extraction_folder),
                         ['app.desktop'])
        self.assertEqual(os.stat(self.path).st_size, before_size)

    def test_corrupt_squashfs_still_raises(self):
        # a file with AI\x02 + squashfs magic is NOT a DwarFS image: the
        # DwarFS branch must not swallow it — the squashfs path fails
        # closed as before
        path = os.path.join(self.tmp, 'bad.appimage')
        header = make_minimal_elf(e_shoff=0x40, e_shentsize=64, e_shnum=1)
        Path(path).write_bytes(header + bytes(64) + b'hsqs' + bytes(16))
        with self.assertRaises(extractor.SquashfsError):
            extractor.load_appimage_metadata(path)


class DwarFSPlanTests(InProcessCliMixin, FakeXDGTestCase):
    """plan_install for a DwarFS image: honest dest names, raw TryExec,
    the no-icon fallback, and the in-place (startup-sync) guarantee."""

    def _write_dwarfs(self, name, extra=b'payload'):
        path = os.path.join(self.sandbox, name)
        _write_dwarfs_appimage(path, extra=extra)
        return path

    def _element_for(self, path):
        el = cli.appimage_provider.create_list_element_from_file(
            path, return_new_el=True)
        cli.appimage_provider.refresh_data(el)
        self.addCleanup(extractor.remove_temp_dir,
                        el.extracted.extraction_folder)
        return el

    def test_plan_fresh_install(self):
        path = self._write_dwarfs('goverlay-2.0-x86_64.AppImage')
        el = self._element_for(path)
        self.assertEqual(el.name, 'goverlay-2.0-x86_64')
        self.assertIsNone(el.version)

        plan = cli.appimage_provider.plan_install(el)
        self.assertEqual(plan.dest_appimage_file,
                         os.path.join(self.managed_dir,
                                      'goverlay2.0x86_64.appimage'))
        self.assertEqual(plan.dest_desktop_file_path,
                         os.path.join(self.applications_dir,
                                      'goverlay2.0x86_64.desktop'))
        # no icon is claimed for a DwarFS image
        self.assertIsNone(plan.icon_bytes)
        self.assertIsNone(plan.dest_icon_file)
        # plan writes nothing; the destination must not exist yet
        self.assertFalse(os.path.exists(plan.dest_desktop_file_path))
        self.assertFalse(os.path.exists(plan.dest_appimage_file))

        entry = plan.desktop_content.decode('utf-8')
        self.assertIn('Name=goverlay-2.0-x86_64', entry)
        self.assertIn('TryExec=' + plan.dest_appimage_file, entry)
        self.assertIn('--exec-with-scale', entry)
        self.assertIn(plan.dest_appimage_file, entry)
        self.assertIn('Icon=applications-other', entry)
        self.assertNotIn('X-AppImage-Version', entry)

    def test_plan_in_place_keeps_own_path(self):
        os.makedirs(self.managed_dir, exist_ok=True)
        path = os.path.join(self.managed_dir,
                            'goverlay-2.0-x86_64.AppImage')
        _write_dwarfs_appimage(path)
        el = self._element_for(path)
        el.update_logic = AppImageUpdateLogic.KEEP
        plan = cli.appimage_provider.plan_install(el, in_place=True)
        self.assertEqual(plan.dest_appimage_file, path)
        self.assertEqual(plan.source_appimage, path)
        self.assertEqual(os.path.dirname(plan.dest_desktop_file_path),
                         self.applications_dir)
        self.assertTrue(plan.dest_desktop_file_path.endswith('.desktop'))

    def test_refresh_data_never_invents_a_version(self):
        path = self._write_dwarfs('goverlay-2.0-x86_64.AppImage')
        el = cli.appimage_provider.create_list_element_from_file(
            path, return_new_el=True)
        cli.appimage_provider.refresh_data(el)
        self.addCleanup(extractor.remove_temp_dir,
                        el.extracted.extraction_folder)
        self.assertEqual(el.name, 'goverlay-2.0-x86_64')
        self.assertIsNone(el.version)
        self.assertEqual(el.desktop_entry.getName(),
                         'goverlay-2.0-x86_64')

    def test_plan_refuses_a_vanished_source(self):
        path = self._write_dwarfs('goverlay-2.0-x86_64.AppImage')
        el = self._element_for(path)
        os.unlink(path)  # vanishes between the metadata read and the plan
        with self.assertRaises(cli.InternalError):
            cli.appimage_provider.plan_install(el)


class DwarFSIntegrateCliTests(InProcessCliMixin, FakeXDGTestCase):
    """--integrate on a DwarFS file, end to end: the file lands in the
    managed folder, the .desktop entry is installed, and nothing in the
    image is executed."""

    def _integrate(self, path, extra_args=('--yes', '--json')):
        return self.run_cmd(cli.cmd_integrate, [path, *extra_args])

    def test_integrate_installs_and_reports_no_version(self):
        source = os.path.join(self.sandbox, 'goverlay-2.0-x86_64.AppImage')
        before = _write_dwarfs_appimage(source, extra=b'X' * 4096)

        out, err, code = self._integrate(source)
        self.assertEqual(code, 0, err)
        payload = _last_json(out)
        self.assertEqual(payload['result'], 'integrated')
        # honest synthesized name; no version invented by the plugin
        self.assertEqual(payload['app']['name'], 'goverlay-2.0-x86_64')
        self.assertIsNone(payload['app']['current_version'])

        # the file was copied to the managed folder and the source removed
        managed = os.path.join(self.managed_dir,
                               'goverlay2.0x86_64.appimage')
        self.assertTrue(os.path.isfile(managed))
        self.assertEqual(Path(managed).read_bytes(), before)
        self.assertEqual(stat.S_IMODE(os.stat(managed).st_mode), 0o755)
        self.assertFalse(os.path.exists(source))

        # the .desktop entry is installed, naming the raw image
        desktop = os.path.join(self.applications_dir,
                               'goverlay2.0x86_64.desktop')
        self.assertTrue(os.path.isfile(desktop))
        text = Path(desktop).read_text()
        self.assertIn('Name=goverlay-2.0-x86_64', text)
        self.assertIn(f'TryExec={managed}', text)
        self.assertIn('--exec-with-scale', text)
        self.assertIn(managed, text)
        self.assertNotIn('X-AppImage-Version', text)

    def test_integrate_never_executes_anything(self):
        source = os.path.join(self.sandbox, 'goverlay-2.0-x86_64.AppImage')
        _write_dwarfs_appimage(source)
        with _no_image_exec(source), \
             mock.patch('os.execve',
                        side_effect=AssertionError(
                            'integrate must never execute')):
            self._integrate(source)

    def test_integrate_second_run_reports_already_integrated(self):
        source = os.path.join(self.sandbox, 'goverlay-2.0-x86_64.AppImage')
        _write_dwarfs_appimage(source)
        out, err, code = self._integrate(source)
        self.assertEqual(code, 0, err)

        # re-integrating the managed copy is the already-integrated path
        managed = os.path.join(self.managed_dir,
                               'goverlay2.0x86_64.appimage')
        out, err, code = self._integrate(managed)
        self.assertEqual(code, 0, err)
        payload = _last_json(out)
        self.assertEqual(payload['result'], 'already-integrated')


class DwarFSSyncCliTests(InProcessCliMixin, FakeXDGTestCase):
    """The startup sync must integrate a bare DwarFS file in the managed
    folder — the path that used to fail outright on DwarFS images."""

    def test_sync_integrates_a_bare_dwarfs_file_in_place(self):
        os.makedirs(self.managed_dir, exist_ok=True)
        path = os.path.join(self.managed_dir,
                            'goverlay-2.0-x86_64.AppImage')
        before = _write_dwarfs_appimage(path, extra=b'X' * 2048)

        out, err, code = self.run_cmd(cli.cmd_sync, ['--json'])
        self.assertEqual(code, 0, err)
        doc = _last_json(out)
        self.assertEqual(doc['result'], 'done')
        self.assertEqual(doc['summary']['total'], 1)
        self.assertEqual(doc['summary']['integrated'], 1)
        self.assertEqual(doc['summary']['failed'], 0)
        self.assertEqual(doc['summary']['skipped'], 0)
        self.assertEqual(doc['integrated'][0]['name'],
                         'goverlay-2.0-x86_64')

        # the file kept its own path and bytes — no copy, no move, no rename
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(Path(path).read_bytes(), before)

        # only the .desktop, the .icons record and the apps.ini are written
        desktop = doc['integrated'][0]['desktop_file_path']
        self.assertTrue(os.path.isfile(desktop))
        self.assertEqual(os.path.dirname(desktop), self.applications_dir)
        text = Path(desktop).read_text()
        self.assertIn('Name=goverlay-2.0-x86_64', text)
        self.assertNotIn('X-AppImage-Version', text)

    def test_sync_second_run_skips_the_landed_dwarfs_file(self):
        os.makedirs(self.managed_dir, exist_ok=True)
        path = os.path.join(self.managed_dir,
                            'goverlay-2.0-x86_64.AppImage')
        before = _write_dwarfs_appimage(path)

        out, err, code = self.run_cmd(cli.cmd_sync, ['--json'])
        self.assertEqual(code, 0, err)
        self.assertEqual(_last_json(out)['summary']['integrated'], 1)

        out, err, code = self.run_cmd(cli.cmd_sync, ['--json'])
        self.assertEqual(code, 0, err)
        doc = _last_json(out)
        self.assertEqual(doc['summary']['integrated'], 0)
        self.assertEqual(doc['summary']['skipped'], 1)
        self.assertEqual(doc['already_integrated'][0]['name'],
                         'goverlay-2.0-x86_64')
        # still the same bytes, still the same path
        self.assertEqual(Path(path).read_bytes(), before)

    def test_sync_reports_a_corrupt_squashfs_as_a_failure(self):
        # a corrupt non-DwarFS image must fail as a per-file failure
        # (never crash the sync, never integrate it)
        os.makedirs(self.managed_dir, exist_ok=True)
        path = os.path.join(self.managed_dir, 'bad.appimage')
        header = make_minimal_elf(e_shoff=0x40, e_shentsize=64, e_shnum=1)
        Path(path).write_bytes(header + bytes(64) + b'hsqs' + bytes(16))

        out, err, code = self.run_cmd(cli.cmd_sync, ['--json'])
        self.assertEqual(code, 0, err)
        doc = _last_json(out)
        self.assertEqual(doc['summary']['failed'], 1)
        self.assertEqual(doc['summary']['integrated'], 0)


if __name__ == '__main__':
    unittest.main()
