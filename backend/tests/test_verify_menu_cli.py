# test_verify_menu_cli.py — end-to-end CLI tests for --verify-menu-entries
# and --remove-duplicate, plus the additive `duplicates` key on the
# mutation verbs' JSON documents.
#
# The scan is pure: it reads the user's applications directory and never
# writes. Removal trashes exactly one entry the scan reported. Tests run
# against an isolated XDG sandbox (see helpers.FakeXDGTestCase).

import json
import os
import shutil
import time
from pathlib import Path

from helpers import FakeXDGTestCase, download_fixture

STATE_REL = os.path.join('io.github.jeffsauer.appimage-bar-widget',
                         'first-run-integrated.json')

from omarchy_appimage.provider import AppImageListElement, InstalledStatus
from omarchy_appimage.ini_config import Config
from omarchy_appimage import jobs


class VerifyMenuCliTests(FakeXDGTestCase):
    def setUp(self):
        super().setUp()
        os.makedirs(self.applications_dir, exist_ok=True)

    # ------------------------------------------------------------- helpers

    def _appimage(self, name='fakeapp.appimage'):
        path = os.path.join(self.managed_dir, name)
        os.makedirs(self.managed_dir, exist_ok=True)
        if not os.path.isfile(path):
            Path(path).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        return path

    def _entry(self, filename, name, appimage=None, keys=None):
        appimage = appimage if appimage is not None else self._appimage()
        path = os.path.join(self.applications_dir, filename)
        lines = ['[Desktop Entry]', f'Name={name}']
        lines.append(f'Exec=env DESKTOPINTEGRATION=1 {appimage}')
        lines.append(f'TryExec={appimage}')
        lines.append('Type=Application')
        lines.append('Terminal=false')
        for key, value in (keys or {}).items():
            lines.append(f'{key}={value}')
        Path(path).write_text('\n'.join(lines) + '\n')
        return path

    def _scan(self):
        proc = self.run_cli('--verify-menu-entries', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    # ---------------------------------------------------------- scan tests

    def test_clean_scan_reports_zero_duplicates(self):
        self._entry('fakeapp.desktop', 'Fake App')
        doc = self._scan()
        self.assertEqual(doc['result'], 'clean')
        self.assertEqual(doc['checked'], 1)
        self.assertEqual(doc['duplicates'], [])
        self.assertEqual(doc['skipped'], [])

    def test_same_name_is_flagged_even_with_different_targets(self):
        self._entry('a.desktop', 'Same Name', self._appimage('a.appimage'))
        self._entry('b.desktop', 'same name', self._appimage('b.appimage'))
        doc = self._scan()
        self.assertEqual(doc['result'], 'duplicates')
        self.assertEqual(len(doc['duplicates']), 1)
        group = doc['duplicates'][0]
        self.assertEqual(group['reason'], 'same-name')
        self.assertEqual(len(group['entries']), 2)

    def test_same_target_is_flagged_even_with_different_names(self):
        appimage = self._appimage()
        self._entry('a.desktop', 'First Name', appimage)
        self._entry('b.desktop', 'Second Name', appimage)
        doc = self._scan()
        self.assertEqual(doc['result'], 'duplicates')
        self.assertEqual(len(doc['duplicates']), 1)
        group = doc['duplicates'][0]
        self.assertEqual(group['reason'], 'same-target')
        self.assertEqual(group['execTarget'], os.path.normpath(appimage))

    def test_same_name_and_target_is_flagged(self):
        appimage = self._appimage()
        self._entry('a.desktop', 'Same Name', appimage)
        self._entry('b.desktop', 'Same Name', appimage)
        doc = self._scan()
        group = doc['duplicates'][0]
        self.assertEqual(group['reason'], 'same-name+same-target')

    def test_version_suffixed_names_are_not_flagged(self):
        # The KEEP-coexistence shape: one app, two version-suffixed entries,
        # one AppImage per version — legitimately distinct, never flagged.
        self._entry('texturecraft.desktop', 'TextureCraft',
                    self._appimage('texturecraft-0.6.0.appimage'))
        self._entry('texturecraft-061.desktop', 'TextureCraft (0.6.1)',
                    self._appimage('texturecraft-0.6.1.appimage'))
        doc = self._scan()
        self.assertEqual(doc['result'], 'clean')
        self.assertEqual(doc['duplicates'], [])

    def test_out_of_scope_entries_are_not_checked(self):
        # A hand-written entry with no AppImage anywhere is never a
        # duplicate candidate, even if another AppImage-derived entry
        # shares its display name.
        out_of_scope = os.path.join(self.applications_dir, 'hand-written.desktop')
        Path(out_of_scope).write_text(
            '[Desktop Entry]\nName=Hand Written\nExec=/usr/bin/hand-written\n'
            'TryExec=/usr/bin/hand-written\nType=Application\n')
        appimage = self._appimage('hand-written.appimage')
        Path(os.path.join(self.applications_dir, 'marker.desktop')).write_text(
            '[Desktop Entry]\nName=Hand Written\nExec=/usr/bin/hand-written\n'
            'X-AppImage-Name=Hand Written\nType=Application\n')
        doc = self._scan()
        self.assertEqual(doc['checked'], 1)
        self.assertEqual(doc['duplicates'], [])

    def test_broken_entry_is_counted_as_skipped_never_raised(self):
        self._entry('fakeapp.desktop', 'Fake App')
        os.mkdir(os.path.join(self.applications_dir, 'broken.desktop'))
        doc = self._scan()
        self.assertEqual(doc['result'], 'clean')
        self.assertEqual(doc['checked'], 1)
        self.assertEqual(len(doc['skipped']), 1)
        self.assertTrue(doc['skipped'][0]['path'].endswith('broken.desktop'))

    def test_missing_applications_directory_is_a_clean_scan(self):
        shutil.rmtree(self.applications_dir)
        proc = self.run_cli('--verify-menu-entries', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'clean')
        self.assertEqual(doc['checked'], 0)


class RemoveDuplicateTests(FakeXDGTestCase):
    def setUp(self):
        super().setUp()
        os.makedirs(self.applications_dir, exist_ok=True)

    # ------------------------------------------------------------- helpers

    def _recorded_entry(self, desktop_name='fakeapp', app_name='Fake App'):
        """An already-integrated app whose .desktop/icon/record exist,
        exactly what --integrate writes."""
        os.makedirs(os.path.join(self.managed_dir, '.icons'), exist_ok=True)
        appimage = os.path.join(self.managed_dir, desktop_name + '.appimage')
        Path(appimage).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        icon = os.path.join(self.managed_dir, '.icons', desktop_name + '.png')
        Path(icon).write_bytes(b'\x89PNG\r\n\x1a\n')
        desktop = os.path.join(self.applications_dir, desktop_name + '.desktop')
        Path(desktop).write_text(f'''[Desktop Entry]
Name={app_name}
Exec=env DESKTOPINTEGRATION=1 {appimage}
TryExec={appimage}
Icon={icon}
Type=Application
Terminal=false
X-AppImage-Version=1.0
''')
        el = AppImageListElement(name=app_name, description='',
                                 provider='AppImage',
                                 installed_status=InstalledStatus.INSTALLED,
                                 file_path=appimage,
                                 desktop_file_path=desktop)
        Config.set_app_config(el, {
            'appimage_path': appimage,
            'desktop_file_path': desktop,
            'icon_path': icon,
            'default_exec_arguments': '',
        })
        return appimage, desktop, icon

    def _record_keys(self):
        return {section for section, _rec in Config.iter_app_records()}

    # ---------------------------------------------------------- remove tests

    def test_json_without_yes_is_a_usage_error(self):
        self._recorded_entry()
        proc = self.run_cli('--remove-duplicate', 'fakeapp.desktop', '--json')
        self.assertEqual(proc.returncode, 2)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'error')
        self.assertIn('--yes', doc['error'])
        # nothing was removed
        self.assertTrue(os.path.isfile(
            os.path.join(self.applications_dir, 'fakeapp.desktop')))

    def test_plugin_owned_entry_loses_icon_and_record_but_not_appimage(self):
        appimage, desktop, icon = self._recorded_entry()
        self.assertEqual(len(self._record_keys()), 1)
        proc = self.run_cli('--remove-duplicate', 'fakeapp.desktop',
                            '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'removed')
        self.assertEqual(doc['entry']['path'], desktop)
        self.assertFalse(os.path.exists(desktop))
        self.assertFalse(os.path.exists(icon))
        self.assertEqual(doc['icon_deleted'], True)
        self.assertEqual(doc['record_deleted'], True)
        self.assertEqual(self._record_keys(), set())
        # the AppImage itself is untouched
        self.assertTrue(os.path.isfile(appimage))

    def test_user_entry_loses_only_the_desktop_file(self):
        # Two same-name user entries (no plugin records): removing one
        # must not touch the other nor the icons.
        os.makedirs(self.managed_dir, exist_ok=True)
        appimage = os.path.join(self.managed_dir, 'user.appimage')
        Path(appimage).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        other = os.path.join(self.applications_dir, 'other.desktop')
        Path(other).write_text(
            '[Desktop Entry]\nName=User App\nExec=env X {p}\nTryExec={p}\n'
            'Type=Application\n'.format(p=appimage))
        own = os.path.join(self.applications_dir, 'mine.desktop')
        Path(own).write_text(
            '[Desktop Entry]\nName=User App\nExec=env X {p}\nTryExec={p}\n'
            'Type=Application\n'.format(p=appimage))
        proc = self.run_cli('--remove-duplicate', 'mine.desktop',
                            '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(os.path.exists(own))
        self.assertTrue(os.path.isfile(other))
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['icon_deleted'], False)
        self.assertEqual(doc['record_deleted'], False)

    def test_missing_icon_reports_icon_deleted_false(self):
        # The recorded icon is gone before the removal runs: the doc must
        # say the icon was not deleted (not pretend it was), while the
        # record still goes away.
        appimage, desktop, icon = self._recorded_entry()
        os.remove(icon)
        proc = self.run_cli('--remove-duplicate', 'fakeapp.desktop',
                            '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'removed')
        self.assertEqual(doc['icon_deleted'], False)
        self.assertEqual(doc['record_deleted'], True)
        self.assertEqual(self._record_keys(), set())
        self.assertTrue(os.path.isfile(appimage))

    def test_icon_trash_failure_reports_icon_deleted_false(self):
        # The icon's directory is unwritable: neither the trash nor the
        # delete fallback can remove the icon, so the doc must say the
        # icon was NOT deleted and the file must remain.
        appimage, desktop, icon = self._recorded_entry()
        icons_dir = os.path.dirname(icon)
        os.chmod(icons_dir, 0o555)
        try:
            proc = self.run_cli('--remove-duplicate', 'fakeapp.desktop',
                                '--yes', '--json')
            self.assertEqual(proc.returncode, 0, proc.stderr)
            doc = json.loads(proc.stdout)
            self.assertEqual(doc['result'], 'removed')
            self.assertEqual(doc['icon_deleted'], False)
            self.assertTrue(os.path.isfile(icon))
            # the record is still plugin-owned bookkeeping: it goes away
            self.assertEqual(doc['record_deleted'], True)
            self.assertEqual(self._record_keys(), set())
            self.assertTrue(os.path.isfile(appimage))
        finally:
            os.chmod(icons_dir, 0o755)

    def test_remove_refuses_a_entry_a_live_job_owns(self):
        appimage, desktop, icon = self._recorded_entry()
        desktop_id = os.path.basename(desktop)
        jobs.write_job(desktop_id, {
            'desktop_id': desktop_id,
            'phase': 'downloading',
            'status': 'downloading',
            'progress': 0.5,
            'heartbeat': time.time(),
            'pid': os.getpid(),
            'message': 'downloading update',
        })
        before = set(os.listdir(self.applications_dir))
        proc = self.run_cli('--remove-duplicate', 'fakeapp.desktop',
                            '--yes', '--json')
        self.assertNotEqual(proc.returncode, 0)
        # nothing was removed
        self.assertEqual(set(os.listdir(self.applications_dir)), before)
        self.assertTrue(os.path.isfile(appimage))

    def test_remove_refuses_an_unknown_target(self):
        proc = self.run_cli('--remove-duplicate', 'does-not-exist.desktop',
                            '--yes', '--json')
        self.assertNotEqual(proc.returncode, 0)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'error')


class MutationHookTests(FakeXDGTestCase):
    """The additive `duplicates` key on the mutation verbs' own documents."""

    def setUp(self):
        super().setUp()
        os.makedirs(self.applications_dir, exist_ok=True)

    def test_remove_doc_carries_the_scan_verdict(self):
        # An integrated fake app plus two same-name user entries that are
        # left behind; the doc must report the surviving duplicates.
        appimage = os.path.join(self.managed_dir, 'fakeapp.appimage')
        os.makedirs(self.managed_dir, exist_ok=True)
        Path(appimage).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        icon = os.path.join(self.managed_dir, '.icons', 'fakeapp.png')
        os.makedirs(os.path.dirname(icon), exist_ok=True)
        Path(icon).write_bytes(b'\x89PNG\r\n\x1a\n')
        desktop = os.path.join(self.applications_dir, 'fakeapp.desktop')
        Path(desktop).write_text(
            '[Desktop Entry]\nName=Fake App\nExec=env X {p}\nTryExec={p}\n'
            'Icon={i}\nType=Application\nTerminal=false\n'.format(p=appimage, i=icon))
        el = AppImageListElement(name='Fake App', description='',
                                 provider='AppImage',
                                 installed_status=InstalledStatus.INSTALLED,
                                 file_path=appimage,
                                 desktop_file_path=desktop)
        Config.set_app_config(el, {
            'appimage_path': appimage,
            'desktop_file_path': desktop,
            'icon_path': icon,
            'default_exec_arguments': '',
        })
        for i in ('one', 'two'):
            user_app = os.path.join(self.managed_dir, f'user-{i}.appimage')
            Path(user_app).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02')
            Path(os.path.join(self.applications_dir, f'user-{i}.desktop')).write_text(
                '[Desktop Entry]\nName=Fake App\nExec=env X {p}\nTryExec={p}\n'
                'Type=Application\n'.format(p=user_app))

        proc = self.run_cli('--remove', appimage, '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'removed')
        self.assertIn('duplicates', doc)
        self.assertEqual(doc['duplicates']['result'], 'duplicates')
        self.assertEqual(len(doc['duplicates']['duplicates']), 1)
        remaining = {os.path.basename(e['path']) for e in
                     doc['duplicates']['duplicates'][0]['entries']}
        self.assertEqual(remaining, {'user-one.desktop', 'user-two.desktop'})

    def test_first_run_doc_carries_the_scan_verdict(self):
        fixture = download_fixture()
        if fixture is None:
            self.skipTest('fixture download unavailable')
        os.makedirs(self.managed_dir, exist_ok=True)
        source = os.path.join(self.managed_dir, 'nvim.appimage')
        shutil.copyfile(fixture, source)
        proc = self.run_cli('--first-run-integrate', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'done')
        self.assertIn('duplicates', doc)
        self.assertEqual(doc['duplicates']['result'], 'clean')
        self.assertEqual(doc['duplicates']['checked'], 1)


class CleanMenuCliTests(FakeXDGTestCase):
    """End-to-end CLI tests for --clean-menu: stale and duplicate AppImage
    menu entries, keeper selection, job-owned refusals and the doc shape."""

    def setUp(self):
        super().setUp()
        os.makedirs(self.applications_dir, exist_ok=True)

    # ------------------------------------------------------------- helpers

    def _appimage(self, name='fakeapp.appimage'):
        path = os.path.join(self.managed_dir, name)
        os.makedirs(self.managed_dir, exist_ok=True)
        if not os.path.isfile(path):
            Path(path).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        return path

    def _entry(self, filename, name, appimage=None):
        appimage = appimage if appimage is not None else self._appimage()
        path = os.path.join(self.applications_dir, filename)
        Path(path).write_text(
            '[Desktop Entry]\nName={n}\nExec=env DESKTOPINTEGRATION=1 {p}\n'
            'TryExec={p}\nType=Application\nTerminal=false\n'.format(
                n=name, p=appimage))
        return path

    def _recorded_entry(self, desktop_name='fakeapp', app_name='Fake App'):
        os.makedirs(os.path.join(self.managed_dir, '.icons'), exist_ok=True)
        appimage = os.path.join(self.managed_dir, desktop_name + '.appimage')
        Path(appimage).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        icon = os.path.join(self.managed_dir, '.icons', desktop_name + '.png')
        Path(icon).write_bytes(b'\x89PNG\r\n\x1a\n')
        desktop = os.path.join(self.applications_dir, desktop_name + '.desktop')
        Path(desktop).write_text(f'''[Desktop Entry]
Name={app_name}
Exec=env DESKTOPINTEGRATION=1 {appimage}
TryExec={appimage}
Icon={icon}
Type=Application
Terminal=false
X-AppImage-Version=1.0
''')
        el = AppImageListElement(name=app_name, description='',
                                 provider='AppImage',
                                 installed_status=InstalledStatus.INSTALLED,
                                 file_path=appimage,
                                 desktop_file_path=desktop)
        Config.set_app_config(el, {
            'appimage_path': appimage,
            'desktop_file_path': desktop,
            'icon_path': icon,
            'default_exec_arguments': '',
        })
        return appimage, desktop, icon

    def _record_keys(self):
        return {section for section, _rec in Config.iter_app_records()}

    # ------------------------------------------------------------- tests

    def test_nothing_to_clean_reports_nothing(self):
        self._entry('fakeapp.desktop', 'Fake App')
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'nothing')
        self.assertEqual(doc['removed'], [])
        self.assertEqual(doc['failed'], [])
        self.assertEqual(doc['skipped'], [])
        self.assertTrue(os.path.isfile(
            os.path.join(self.applications_dir, 'fakeapp.desktop')))

    def test_stale_entry_is_removed(self):
        # The entry points at a missing AppImage: it is stale and goes.
        appimage = os.path.join(self.managed_dir, 'gone.appimage')
        entry = self._entry('stale.desktop', 'Stale App', appimage)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'cleaned')
        self.assertEqual(len(doc['removed']), 1)
        self.assertEqual(doc['removed'][0]['path'], entry)
        self.assertEqual(doc['removed'][0]['reason'], 'stale')
        self.assertFalse(os.path.exists(entry))
        self.assertEqual(doc['duplicates']['result'], 'clean')

    def test_live_entry_is_never_removed(self):
        self._appimage()
        self._entry('fakeapp.desktop', 'Fake App')
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'nothing')
        self.assertTrue(os.path.isfile(
            os.path.join(self.applications_dir, 'fakeapp.desktop')))

    def test_duplicate_group_keeps_plugin_owned_entry_and_removes_user(self):
        # Both live, same display name: the plugin-owned entry is the
        # keeper; the user entry is removed; icon and record stay put.
        appimage, desktop, icon = self._recorded_entry()
        user_app = os.path.join(self.managed_dir, 'user.appimage')
        Path(user_app).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02')
        user_entry = self._entry('user-copy.desktop', 'Fake App', user_app)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'cleaned')
        self.assertEqual(len(doc['removed']), 1)
        self.assertEqual(doc['removed'][0]['path'], user_entry)
        self.assertEqual(doc['removed'][0]['reason'], 'duplicate')
        self.assertEqual(len(doc['kept']), 1)
        self.assertEqual(doc['kept'][0]['path'], desktop)
        self.assertEqual(doc['kept'][0]['reason'], 'duplicate-keeper')
        self.assertFalse(os.path.exists(user_entry))
        # keeper, icon, record all survive — the AppImage is untouched too
        self.assertTrue(os.path.isfile(desktop))
        self.assertTrue(os.path.isfile(icon))
        self.assertTrue(os.path.isfile(appimage))
        self.assertTrue(len(self._record_keys()) == 1)

    def test_fully_stale_group_is_removed_whole(self):
        # Both entries point at missing AppImages: no keeper, the whole
        # group goes.
        appimage = os.path.join(self.managed_dir, 'gone.appimage')
        self._entry('one.desktop', 'Same Name', appimage)
        self._entry('two.desktop', 'Same Name', appimage)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'cleaned')
        self.assertEqual(len(doc['removed']), 2)
        self.assertEqual(doc['kept'], [])
        for entry in doc['removed']:
            self.assertEqual(entry['reason'], 'stale')
        self.assertEqual(os.listdir(self.applications_dir), [])

    def test_job_owned_entry_is_skipped_not_fatal(self):
        # A stale plugin-owned entry (a live job owns it, so it must stay)
        # plus a stale plain user entry (plain stale, must go).
        appimage, desktop, icon = self._recorded_entry()
        desktop_id = os.path.basename(desktop)
        jobs.write_job(desktop_id, {
            'desktop_id': desktop_id,
            'phase': 'downloading',
            'status': 'downloading',
            'progress': 0.5,
            'heartbeat': time.time(),
            'pid': os.getpid(),
            'message': 'downloading update',
        })
        os.remove(appimage)  # the entry's target is gone -> stale
        user_entry = self._entry('user-copy.desktop', 'User App',
                                 os.path.join(self.managed_dir, 'gone-user.appimage'))
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        # the job-owned plugin entry is skipped; the user entry is removed
        self.assertEqual(len(doc['skipped']), 1)
        self.assertEqual(doc['skipped'][0]['path'], desktop)
        self.assertEqual(len(doc['removed']), 1)
        self.assertEqual(doc['removed'][0]['path'], user_entry)
        self.assertTrue(os.path.isfile(desktop))
        self.assertFalse(os.path.exists(user_entry))
        self.assertTrue(os.path.isfile(icon))

    def test_all_candidates_job_owned_reports_skipped(self):
        appimage, desktop, icon = self._recorded_entry()
        desktop_id = os.path.basename(desktop)
        jobs.write_job(desktop_id, {
            'desktop_id': desktop_id,
            'phase': 'downloading',
            'status': 'downloading',
            'progress': 0.5,
            'heartbeat': time.time(),
            'pid': os.getpid(),
            'message': 'downloading update',
        })
        # No duplicate partners: the plugin entry is stale and job-owned.
        os.remove(appimage)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'skipped')
        self.assertEqual(len(doc['removed']), 0)
        self.assertEqual(len(doc['skipped']), 1)
        self.assertTrue(os.path.isfile(desktop))

    def test_json_without_yes_is_a_usage_error(self):
        proc = self.run_cli('--clean-menu', '--json')
        self.assertEqual(proc.returncode, 2)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'error')
        self.assertIn('--yes', doc['error'])

    def test_positional_argument_is_a_usage_error(self):
        proc = self.run_cli('--clean-menu', 'some.desktop', '--yes', '--json')
        self.assertEqual(proc.returncode, 2)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['result'], 'error')

    def test_unknown_option_is_a_usage_error(self):
        proc = self.run_cli('--clean-menu', '--bogus', '--yes', '--json')
        self.assertEqual(proc.returncode, 2)

    def test_delete_flag_removes_permanently(self):
        appimage = os.path.join(self.managed_dir, 'gone.appimage')
        entry = self._entry('stale.desktop', 'Stale App', appimage)
        proc = self.run_cli('--clean-menu', '--yes', '--json', '--delete')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertEqual(doc['deleted_permanently'], True)
        self.assertFalse(os.path.exists(entry))

    def test_doc_carries_the_fresh_scan_after_cleanup(self):
        # A stale entry plus an unrelated clean entry: after the cleanup,
        # the additive duplicates doc shows the surviving clean scan.
        self._entry('stale.desktop', 'Stale App',
                    os.path.join(self.managed_dir, 'gone.appimage'))
        self._entry('fakeapp.desktop', 'Fake App')
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = json.loads(proc.stdout)
        self.assertIn('duplicates', doc)
        self.assertEqual(doc['duplicates']['result'], 'clean')
        self.assertEqual(doc['duplicates']['checked'], 1)
