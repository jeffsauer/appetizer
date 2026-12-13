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

from test_icon import build_png

from appetizer.icon import sanitize_icon as _sanitize_icon, retained_bytes as _retained_bytes

from appetizer.desktop_entry import DesktopEntry
from appetizer.provider import AppImageListElement, InstalledStatus
from appetizer.ini_config import Config
from appetizer import jobs
from appetizer import launch
from appetizer.constants import backend_dir


def _last_json(out):
    """The result document of a --json run: the last stdout line.
    A --json sync/clean-menu also emits progress documents ahead of it,
    so callers read the last line, never the whole stream."""
    return json.loads(out.splitlines()[-1])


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
        return _last_json(proc.stdout)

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
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'clean')
        self.assertEqual(doc['checked'], 0)


    def _outside_appimage(self, name='outside.appimage'):
        path = os.path.join(self.home, 'Outside', name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.isfile(path):
            Path(path).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        return path

    def test_outside_folder_entry_is_reported_and_flagged(self):
        # A live entry whose AppImage lives outside the managed folder: it
        # is checked, reported as out-of-folder (never a duplicate), and
        # flags the scan.
        self._entry('fakeapp.desktop', 'Fake App')
        outside = self._outside_appimage()
        entry = self._entry('outside.desktop', 'Outside App', outside)
        doc = self._scan()
        self.assertEqual(doc['result'], 'duplicates')
        self.assertEqual(doc['checked'], 2)
        self.assertEqual(doc['duplicates'], [])
        self.assertEqual(len(doc['outside_managed_folder']), 1)
        report = doc['outside_managed_folder'][0]
        self.assertEqual(report['path'], entry)
        self.assertEqual(report['name'], 'Outside App')
        self.assertEqual(report['execTarget'], os.path.normpath(outside))
        self.assertEqual(report['kind'], 'user')

    def test_clean_scan_reports_no_outside_entries(self):
        self._entry('fakeapp.desktop', 'Fake App')
        doc = self._scan()
        self.assertEqual(doc['outside_managed_folder'], [])
        self.assertEqual(doc['result'], 'clean')

    def test_outside_folder_entry_in_a_group_is_reported_in_both(self):
        # Same display name, one in-folder and one out-of-folder entry:
        # the out-of-folder one appears in the group AND in the outside
        # list (it is both a duplicate partner and out of the managed
        # folder — the folder rule wins in --clean-menu).
        self._entry('a.desktop', 'Same Name', self._appimage())
        self._entry('b.desktop', 'Same Name', self._outside_appimage())
        doc = self._scan()
        self.assertEqual(doc['result'], 'duplicates')
        self.assertEqual(len(doc['duplicates']), 1)
        self.assertEqual(len(doc['outside_managed_folder']), 1)
        self.assertEqual(doc['outside_managed_folder'][0]['name'], 'Same Name')

    def test_env_token_exec_resolves_the_image_target(self):
        # A form-app-style entry: the AppImage is carried in an env
        # assignment inside Exec, while TryExec names a launcher script.
        # The scan must resolve the image, not the launcher.
        image = self._appimage('form.appimage')
        launcher = os.path.join(self.home, 'share', 'myapp', 'myapp-launch')
        os.makedirs(os.path.dirname(launcher), exist_ok=True)
        Path(launcher).write_text('#!/bin/sh\n')
        entry = os.path.join(self.applications_dir, 'form.desktop')
        Path(entry).write_text(
            '[Desktop Entry]\nName=Form App\n'
            'Exec=env "MYAPP_PROGRAM={}" "{}" %F\n'
            'TryExec={}\n'
            'Type=Application\n'.format(image, launcher, launcher))
        doc = self._scan()
        self.assertEqual(doc['result'], 'clean')
        self.assertEqual(doc['checked'], 1)
        self.assertEqual(doc['outside_managed_folder'], [])

    def test_out_of_folder_env_token_exec_is_reported_as_outside(self):
        # Same shape, but the image lives outside the managed folder:
        # reported as out-of-folder, never a duplicate.
        outside = self._outside_appimage('outside.appimage')
        launcher = os.path.join(self.home, 'share', 'myapp', 'myapp-launch')
        os.makedirs(os.path.dirname(launcher), exist_ok=True)
        Path(launcher).write_text('#!/bin/sh\n')
        entry = os.path.join(self.applications_dir, 'outside-form.desktop')
        Path(entry).write_text(
            '[Desktop Entry]\nName=Outside Form\n'
            'Exec=env "MYAPP_PROGRAM={}" "{}" %F\n'
            'TryExec={}\n'
            'Type=Application\n'.format(outside, launcher, launcher))
        doc = self._scan()
        self.assertEqual(len(doc['outside_managed_folder']), 1)
        self.assertEqual(doc['outside_managed_folder'][0]['path'], entry)
        self.assertEqual(doc['outside_managed_folder'][0]['execTarget'],
                         os.path.normpath(outside))

    def test_unjudgeable_target_is_never_reported_as_outside(self):
        # A relative target's containment cannot be proven: the entry is
        # still checked but must never be reported as out-of-folder.
        entry = os.path.join(self.applications_dir, 'relative.desktop')
        Path(entry).write_text(
            '[Desktop Entry]\nName=Relative App\nExec=env X relative/app.appimage\n'
            'TryExec=relative/app.appimage\nType=Application\n')
        doc = self._scan()
        self.assertEqual(doc['checked'], 1)
        self.assertEqual(doc['duplicates'], [])
        self.assertEqual(doc['outside_managed_folder'], [])
        self.assertEqual(doc['result'], 'clean')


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
        doc = _last_json(proc.stdout)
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
        doc = _last_json(proc.stdout)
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
        doc = _last_json(proc.stdout)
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
        doc = _last_json(proc.stdout)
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
            doc = _last_json(proc.stdout)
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

    def test_remove_refuses_an_outside_folder_entry(self):
        # An out-of-folder entry is not Appetizer's to remove: the scan
        # reports it, but the removal verb refuses.
        outside = os.path.join(self.home, 'Outside', 'outside.appimage')
        os.makedirs(os.path.dirname(outside), exist_ok=True)
        Path(outside).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        entry = os.path.join(self.applications_dir, 'outside.desktop')
        Path(entry).write_text(
            '[Desktop Entry]\nName=Outside App\n'
            f'Exec=env DESKTOPINTEGRATION=1 {outside}\n'
            f'TryExec={outside}\n'
            'Type=Application\n')
        proc = self.run_cli('--remove-duplicate', 'outside.desktop',
                            '--yes', '--json')
        self.assertNotEqual(proc.returncode, 0)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'error')
        self.assertIn('managed folder', doc['error'])
        self.assertTrue(os.path.exists(entry))

    def test_remove_refuses_an_unknown_target(self):
        proc = self.run_cli('--remove-duplicate', 'does-not-exist.desktop',
                            '--yes', '--json')
        self.assertNotEqual(proc.returncode, 0)
        doc = _last_json(proc.stdout)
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
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'removed')
        self.assertIn('duplicates', doc)
        self.assertEqual(doc['duplicates']['result'], 'duplicates')
        self.assertEqual(len(doc['duplicates']['duplicates']), 1)
        remaining = {os.path.basename(e['path']) for e in
                     doc['duplicates']['duplicates'][0]['entries']}
        self.assertEqual(remaining, {'user-one.desktop', 'user-two.desktop'})

    def test_sync_doc_carries_the_scan_verdict(self):
        fixture = download_fixture()
        if fixture is None:
            self.skipTest('fixture download unavailable')
        os.makedirs(self.managed_dir, exist_ok=True)
        source = os.path.join(self.managed_dir, 'nvim.appimage')
        shutil.copyfile(fixture, source)
        proc = self.run_cli('--sync', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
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
        doc = _last_json(proc.stdout)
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
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'cleaned')
        self.assertEqual(len(doc['removed']), 1)
        self.assertEqual(doc['removed'][0]['path'], entry)
        self.assertEqual(doc['removed'][0]['reason'], 'stale')
        self.assertFalse(os.path.exists(entry))
        self.assertEqual(doc['duplicates']['result'], 'clean')

    def test_cleaning_progress_documents_precede_the_result(self):
        appimage = os.path.join(self.managed_dir, 'gone.appimage')
        self._entry('stale.desktop', 'Stale App', appimage)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        docs = [json.loads(line) for line in proc.stdout.splitlines()
                if line.strip()]
        progress = [d for d in docs if d.get('event') == 'progress']
        self.assertEqual([d['phase'] for d in progress], ['cleaning'])
        self.assertEqual(progress[0]['name'], 'Stale App')
        for doc in docs:
            self.assertEqual(doc['schema_version'], 1)
        # the result document is unchanged and still last
        self.assertNotIn('event', docs[-1])
        self.assertEqual(docs[-1]['result'], 'cleaned')

    def test_plain_cleanup_emits_no_progress_documents(self):
        appimage = os.path.join(self.managed_dir, 'gone.appimage')
        self._entry('stale.desktop', 'Stale App', appimage)
        proc = self.run_cli('--clean-menu', '--yes')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for line in proc.stdout.splitlines():
            self.assertFalse(line.startswith('{'))

    def test_live_entry_is_never_removed(self):
        self._appimage()
        self._entry('fakeapp.desktop', 'Fake App')
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'nothing')
        self.assertTrue(os.path.isfile(
            os.path.join(self.applications_dir, 'fakeapp.desktop')))

    def test_duplicate_group_keeps_recorded_entry_and_removes_user(self):
        # Both live, same display name: the recorded entry is the keeper;
        # the hand-placed, unrecorded entry is removed; icon and record
        # stay put.
        appimage, desktop, icon = self._recorded_entry()
        user_app = os.path.join(self.managed_dir, 'user.appimage')
        Path(user_app).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02')
        user_entry = self._entry('user-copy.desktop', 'Fake App', user_app)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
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
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'cleaned')
        self.assertEqual(len(doc['removed']), 2)
        self.assertEqual(doc['kept'], [])
        for entry in doc['removed']:
            self.assertEqual(entry['reason'], 'stale')
        self.assertEqual(os.listdir(self.applications_dir), [])

    def test_job_owned_entry_is_skipped_not_fatal(self):
        # A stale plugin-owned entry (a live job owns it, so it must stay)
        # plus a stale unrecorded entry (plain stale, must go).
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
        doc = _last_json(proc.stdout)
        # the job-owned plugin entry is skipped; the unrecorded entry is removed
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
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'skipped')
        self.assertEqual(len(doc['removed']), 0)
        self.assertEqual(len(doc['skipped']), 1)
        self.assertTrue(os.path.isfile(desktop))

    def test_json_without_yes_is_a_usage_error(self):
        proc = self.run_cli('--clean-menu', '--json')
        self.assertEqual(proc.returncode, 2)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'error')
        self.assertIn('--yes', doc['error'])

    def test_positional_argument_is_a_usage_error(self):
        proc = self.run_cli('--clean-menu', 'some.desktop', '--yes', '--json')
        self.assertEqual(proc.returncode, 2)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'error')

    def test_unknown_option_is_a_usage_error(self):
        proc = self.run_cli('--clean-menu', '--bogus', '--yes', '--json')
        self.assertEqual(proc.returncode, 2)

    def test_delete_flag_removes_permanently(self):
        appimage = os.path.join(self.managed_dir, 'gone.appimage')
        entry = self._entry('stale.desktop', 'Stale App', appimage)
        proc = self.run_cli('--clean-menu', '--yes', '--json', '--delete')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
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
        doc = _last_json(proc.stdout)
        self.assertIn('duplicates', doc)
        self.assertEqual(doc['duplicates']['result'], 'clean')
        self.assertEqual(doc['duplicates']['checked'], 1)


    def _outside_appimage(self, name='outside.appimage'):
        path = os.path.join(self.home, 'Outside', name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.isfile(path):
            Path(path).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        return path

    def test_outside_folder_entry_is_never_removed(self):
        # A live out-of-folder entry is left alone: the plugin manages
        # only the managed folder, so a user- or tool-installed entry is
        # never a removal candidate.
        outside = self._outside_appimage()
        entry = self._entry('outside.desktop', 'Outside App', outside)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'nothing')
        self.assertEqual(len(doc['removed']), 0)
        self.assertTrue(os.path.exists(entry))
        # the AppImage file is untouched
        self.assertTrue(os.path.isfile(outside))
        # reported out-of-folder by the scan, never removed
        self.assertEqual(doc['duplicates']['outside_managed_folder'],
                         [{'path': entry, 'name': 'Outside App',
                           'execTarget': os.path.normpath(outside),
                           'kind': 'user'}])

    def test_stale_outside_folder_entry_is_never_removed(self):
        # A stale out-of-folder entry is still left alone: even with a
        # missing target, the folder rule is the policy — the plugin
        # does not touch what it does not manage.
        outside = self._outside_appimage('gone.appimage')
        os.remove(outside)
        entry = self._entry('stale-outside.desktop', 'Stale Outside', outside)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'nothing')
        self.assertEqual(len(doc['removed']), 0)
        self.assertTrue(os.path.exists(entry))

    def test_outside_group_member_is_left_alone_and_folder_keeper_survives(self):
        # Same display name: one live in-folder plugin-owned entry (the
        # keeper) and one live out-of-folder user entry — the out-of-folder
        # entry is kept, never removed.
        appimage, desktop, icon = self._recorded_entry()
        outside = self._outside_appimage()
        user_entry = self._entry('user-outside.desktop', 'Fake App', outside)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertEqual(len(doc['removed']), 0)
        self.assertTrue(os.path.exists(user_entry))
        self.assertTrue(os.path.exists(desktop))
        self.assertTrue(os.path.isfile(icon))
        self.assertTrue(os.path.isfile(appimage))
        self.assertEqual(len(self._record_keys()), 1)
        kept_paths = {k['path']: k['reason'] for k in doc['kept']}
        self.assertEqual(kept_paths.get(desktop), 'duplicate-keeper')
        self.assertEqual(kept_paths.get(user_entry), 'not-managed')

    def test_out_of_folder_group_with_no_folder_keeper_is_left_alone(self):
        # Both entries are out of the managed folder living the same
        # missing target: no in-folder keeper exists, and nothing is
        # touched — the plugin does not manage them.
        outside = self._outside_appimage('gone.appimage')
        os.remove(outside)
        self._entry('one-outside.desktop', 'Same Name', outside)
        self._entry('two-outside.desktop', 'Same Name', outside)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'nothing')
        self.assertEqual(len(doc['removed']), 0)
        self.assertEqual(len(doc['kept']), 2)
        for item in doc['kept']:
            self.assertEqual(item['reason'], 'not-managed')
        self.assertEqual(len(os.listdir(self.applications_dir)), 2)


class CleanMenuIconsTests(FakeXDGTestCase):
    """The icon-verification phase of --clean-menu.

    A plugin-owned entry whose icon is missing on disk or refused by the
    gate is restored byte-for-byte from the AppImage; a usable retained
    icon whose .desktop points elsewhere is re-pointed at it; hand-set
    icons, hand-written user entries and entries the scan is removing (or
    a live update job owns) are left entirely alone. The AppImage file is
    never modified by any of it.
    """

    def setUp(self):
        super().setUp()
        os.makedirs(self.applications_dir, exist_ok=True)

    # helpers ------------------------------------------------------------

    def _fake_appimage(self, name='fakeapp.appimage'):
        path = os.path.join(self.managed_dir, name)
        os.makedirs(self.managed_dir, exist_ok=True)
        if not os.path.isfile(path):
            Path(path).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        return path

    def _recorded_entry(self, desktop_name='fakeapp', app_name='Fake App',
                        png_bytes=None):
        os.makedirs(os.path.join(self.managed_dir, '.icons'), exist_ok=True)
        appimage = self._fake_appimage(desktop_name + '.appimage')
        icon = os.path.join(self.managed_dir, '.icons', desktop_name + '.png')
        Path(icon).write_bytes(png_bytes if png_bytes is not None
                               else build_png())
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

    def _fixture_entry(self, desktop_name='nvim', app_name='Neovim'):
        """A recorded entry whose AppImage is the real fixture (it ships
        a discoverable PNG icon). Skips when unavailable."""
        fixture = download_fixture()
        if fixture is None:
            self.skipTest('fixture download unavailable')
        os.makedirs(os.path.join(self.managed_dir, '.icons'), exist_ok=True)
        appimage = os.path.join(self.managed_dir, desktop_name + '.appimage')
        shutil.copy(fixture, appimage)
        os.chmod(appimage, 0o755)
        desktop = os.path.join(self.applications_dir, desktop_name + '.desktop')
        icon = os.path.join(self.managed_dir, '.icons', desktop_name + '.png')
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

    def _record(self):
        records = [rec for _section, rec in Config.iter_app_records()]
        self.assertEqual(len(records), 1)
        return records[0]

    def _verdict_for(self, doc, stem):
        for v in doc['icons']:
            if v['stem'] == stem:
                return v
        self.fail(f'no icon verdict for {stem}')

    def _desktop_icon(self, path):
        return DesktopEntry(path=path).Icon

    # icons present ------------------------------------------------------

    def test_present_icon_is_left_alone(self):
        appimage, desktop, icon = self._recorded_entry()
        icon_bytes_before = Path(icon).read_bytes()
        desktop_bytes_before = Path(desktop).read_bytes()
        appimage_bytes_before = Path(appimage).read_bytes()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'nothing')
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'present')
        self.assertEqual(verdict['icon_file'], icon)
        self.assertEqual(self._desktop_icon(desktop), icon)
        self.assertEqual(Path(icon).read_bytes(), icon_bytes_before)
        self.assertEqual(Path(desktop).read_bytes(), desktop_bytes_before)
        self.assertEqual(Path(appimage).read_bytes(), appimage_bytes_before)
        self.assertEqual(self._record()['icon_path'], icon)

    def test_present_icon_with_stale_record_repoints_the_record(self):
        # .desktop and icon are both usable; apps.ini still points at a
        # file that is not the real icon. The bookkeeping is repaired
        # silently and nothing else changes.
        appimage, desktop, icon = self._recorded_entry()
        rec = self._record()
        pseudo = type('Pseudo', (), {
            'file_path': rec['appimage_path'], 'name': rec.get('name', '')})()
        data = dict(rec)
        data['icon_path'] = os.path.join(self.managed_dir, '.icons',
                                         'gone.png')
        Config.set_app_config(pseudo, data)
        appimage_bytes_before = Path(appimage).read_bytes()
        desktop_bytes_before = Path(desktop).read_bytes()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'present')
        self.assertEqual(verdict['icon_file'], icon)
        self.assertEqual(self._record()['icon_path'], icon)
        self.assertEqual(Path(desktop).read_bytes(), desktop_bytes_before)
        self.assertEqual(Path(appimage).read_bytes(), appimage_bytes_before)

    def test_usable_icon_with_wrong_desktop_is_repointed(self):
        # The retained icon passes the gate but the .desktop points at
        # something else: re-point it, leave the file itself alone.
        appimage, desktop, icon = self._recorded_entry()
        entry = DesktopEntry(path=desktop)
        entry.Icon = 'applications-other'
        entry.write_file(desktop)
        icon_bytes_before = Path(icon).read_bytes()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'cleaned')
        self.assertEqual(doc['message'],
                         'Re-pointed 1 menu entry at its icon.')
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'linked')
        self.assertEqual(verdict['icon_file'], icon)
        self.assertEqual(self._desktop_icon(desktop), icon)
        self.assertEqual(Path(icon).read_bytes(), icon_bytes_before)
        self.assertEqual(self._record()['icon_path'], icon)

    # restoring icons from the AppImage -----------------------------------

    def test_missing_icon_is_restored_from_the_appimage(self):
        appimage, desktop, icon = self._fixture_entry()
        appimage_bytes_before = Path(appimage).read_bytes()
        desktop_bytes_before = Path(desktop).read_bytes()
        Path(icon).unlink(missing_ok=True)
        # the record still points at the missing icon, as the live system
        # would after an .icons wipe
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'cleaned')
        self.assertEqual(doc['message'],
                         'Restored 1 icon from its AppImage.')
        verdict = self._verdict_for(doc, 'nvim')
        self.assertEqual(verdict['verdict'], 'restored')
        self.assertEqual(verdict['icon_file'], icon)
        self.assertTrue(os.path.isfile(icon))
        self.assertEqual(Path(desktop).read_bytes(), desktop_bytes_before)
        # the restored icon passes the gate, and the record points at it
        data, fmt = self._read_icon(icon)
        self.assertIsNotNone(_sanitize_icon(data, fmt))
        self.assertEqual(DesktopEntry(path=desktop).Icon, icon)
        self.assertEqual(self._record()['icon_path'], icon)
        # the AppImage is untouched
        self.assertEqual(Path(appimage).read_bytes(), appimage_bytes_before)

    def test_icon_restore_emits_cleaning_progress(self):
        appimage, desktop, icon = self._fixture_entry()
        Path(icon).unlink(missing_ok=True)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        docs = [json.loads(line) for line in proc.stdout.splitlines()
                if line.strip()]
        progress = [d for d in docs if d.get('event') == 'progress']
        self.assertEqual([d['phase'] for d in progress], ['cleaning'])
        self.assertEqual(progress[0]['name'], 'Neovim')
        self.assertNotIn('event', docs[-1])

    def test_restore_is_idempotent(self):
        appimage, desktop, icon = self._fixture_entry()
        Path(icon).unlink(missing_ok=True)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        restored_bytes = Path(icon).read_bytes()
        desktop_after = Path(desktop).read_bytes()
        # a second run sees a proved, correctly-pointed icon: nothing to do
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'nothing')
        verdict = self._verdict_for(doc, 'nvim')
        self.assertEqual(verdict['verdict'], 'present')
        self.assertEqual(Path(icon).read_bytes(), restored_bytes)
        self.assertEqual(Path(desktop).read_bytes(), desktop_after)

    def test_junk_icon_at_the_expected_path_is_restored(self):
        # A refuse-able file where the real icon belongs is not evidence
        # that the icon is fine: the AppImage re-proves it.
        appimage, desktop, icon = self._fixture_entry()
        Path(icon).write_bytes(b'not a png at all')
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'nvim')
        self.assertEqual(verdict['verdict'], 'restored')
        self.assertEqual(verdict['icon_file'], icon)
        data, fmt = self._read_icon(icon)
        self.assertIsNotNone(_sanitize_icon(data, fmt))
        self.assertEqual(DesktopEntry(path=desktop).Icon, icon)

    def test_missing_hand_set_icon_is_repaired(self):
        # A hand-set Icon whose file no longer exists is a broken choice,
        # not a deliberate one: the same restore/re-point the plugin gives
        # a missing plugin-owned icon. The hand-set path is never kept.
        appimage, desktop, icon = self._fixture_entry()
        hand_icon = os.path.join(self.home, 'gone-hand-set.png')
        entry = DesktopEntry(path=desktop)
        entry.Icon = hand_icon
        entry.write_file(desktop)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'nvim')
        self.assertEqual(verdict['verdict'], 'restored')
        self.assertEqual(verdict['icon_file'], icon)
        self.assertEqual(self._desktop_icon(desktop), icon)
        self.assertEqual(self._record()['icon_path'], icon)
        self.assertFalse(os.path.exists(hand_icon))

    def test_missing_hand_set_icon_without_image_icon_falls_back(self):
        # The AppImage ships no icon and the hand-set Icon is missing:
        # the menu must not keep pointing at a broken file.
        appimage, desktop, icon = self._recorded_entry()
        hand_icon = os.path.join(self.home, 'gone-hand-set.png')
        entry = DesktopEntry(path=desktop)
        entry.Icon = hand_icon
        entry.write_file(desktop)
        Path(icon).unlink()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'no-icon-in-appimage')
        self.assertEqual(self._desktop_icon(desktop), 'applications-other')
        self.assertEqual(self._record()['icon_path'], '')

    def _read_icon(self, path):
        data, fmt = _retained_bytes(path)
        self.assertIsNotNone(data)
        return data, fmt

    # no icon in the AppImage ----------------------------------------------

    def test_appimage_without_icon_is_reported_and_falls_back(self):
        # A plugin-owned entry whose .desktop points at a missing icon and
        # whose AppImage carries no icon: the .desktop is re-pointed at
        # the generic fallback and the record is cleared.
        appimage, desktop, icon = self._recorded_entry()
        Path(icon).unlink()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'cleaned')
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'no-icon-in-appimage')
        self.assertEqual(verdict['icon_file'], '')
        self.assertEqual(self._desktop_icon(desktop), 'applications-other')
        self.assertEqual(self._record()['icon_path'], '')
        self.assertIn('1 app ships no icon', doc['message'])

    def test_appimage_without_icon_keeps_hand_fallback(self):
        # The entry already points at the generic fallback: nothing to do.
        appimage, desktop, icon = self._recorded_entry()
        entry = DesktopEntry(path=desktop)
        entry.Icon = 'applications-other'
        entry.write_file(desktop)
        Path(icon).unlink()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'no-icon-in-appimage')
        self.assertEqual(self._desktop_icon(desktop), 'applications-other')

    # hand-set icons and user entries -------------------------------------

    def test_hand_set_icon_is_never_touched(self):
        # The .desktop was hand-edited to point at a user-owned file:
        # the user owns that icon; the plugin does not manage it.
        hand_icon = os.path.join(self.home, 'hand-set.png')
        Path(hand_icon).write_bytes(build_png())
        appimage, desktop, icon = self._recorded_entry()
        entry = DesktopEntry(path=desktop)
        entry.Icon = hand_icon
        entry.write_file(desktop)
        record = self._record()
        old_icon_path = record['icon_path']
        desktop_bytes_before = Path(desktop).read_bytes()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'present')
        self.assertEqual(verdict['icon_file'], hand_icon)
        # .desktop, icon files and the record all untouched — the record
        # must not end up pointing at a file removal would delete
        self.assertEqual(desktop_bytes_before, Path(desktop).read_bytes())
        self.assertTrue(os.path.isfile(hand_icon))
        self.assertEqual(self._record()['icon_path'], old_icon_path)

    def test_hand_placed_entry_is_plugin_owned(self):
        # An AppImage placed in the managed folder before the plugin knew
        # about it (no apps.ini record) is plugin-owned: its icon is
        # verified and the AppImage is never modified. The .desktop stays
        # pointing at the hand-written fallback — the AppImage ships no
        # icon, so nothing is written.
        appimage = self._fake_appimage('user.appimage')
        desktop = os.path.join(self.applications_dir, 'user.desktop')
        Path(desktop).write_text(f'''[Desktop Entry]
Name=User App
Exec=env DESKTOPINTEGRATION=1 {appimage}
TryExec={appimage}
Icon=applications-other
Type=Application
Terminal=false
''')
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'user')
        self.assertEqual(verdict['verdict'], 'no-icon-in-appimage')
        self.assertEqual(self._desktop_icon(desktop), 'applications-other')
        self.assertTrue(os.path.isfile(desktop))
        # no apps.ini record was created for a hand-placed entry
        records = [rec for _section, rec in Config.iter_app_records()]
        self.assertEqual(records, [])

    def test_hand_placed_entry_is_restored_from_the_appimage(self):
        # The real fixture AppImage ships a PNG icon: a hand-placed entry
        # whose .icons file is missing gets it back, byte for byte, and
        # its .desktop is re-pointed at the restored file. No record is
        # created — the entry is simply managed like any plugin-owned one.
        fixture = download_fixture()
        if fixture is None:
            self.skipTest('fixture download unavailable')
        os.makedirs(self.managed_dir, exist_ok=True)
        appimage = os.path.join(self.managed_dir, 'nvim.appimage')
        shutil.copy(fixture, appimage)
        os.chmod(appimage, 0o755)
        desktop = os.path.join(self.applications_dir, 'nvim.desktop')
        icon = os.path.join(self.managed_dir, '.icons', 'nvim.png')
        Path(desktop).write_text(f'''[Desktop Entry]
Name=Neovim
Exec=env DESKTOPINTEGRATION=1 {appimage}
TryExec={appimage}
Icon={icon}
Type=Application
Terminal=false
''')
        appimage_bytes_before = Path(appimage).read_bytes()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'nvim')
        self.assertEqual(verdict['verdict'], 'restored')
        self.assertEqual(verdict['icon_file'], icon)
        self.assertTrue(os.path.isfile(icon))
        self.assertEqual(self._desktop_icon(desktop), icon)
        self.assertEqual(Path(appimage).read_bytes(), appimage_bytes_before)
        records = [rec for _section, rec in Config.iter_app_records()]
        self.assertEqual(records, [])

    def test_unjudgeable_entry_is_skipped_user(self):
        # A plugin-flavored entry whose .desktop cannot be read as
        # AppImage-derived with a provable target (a bare X-AppImage-Name
        # marker, no target): ownership cannot be proven, so it rides
        # skipped-user rather than being managed.
        desktop = os.path.join(self.applications_dir, 'marker.desktop')
        Path(desktop).write_text('''[Desktop Entry]
Name=Marker App
Exec=/usr/bin/marker
X-AppImage-Name=Marker App
Type=Application
Terminal=false
''')
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'marker')
        self.assertEqual(verdict['verdict'], 'skipped-user')
        self.assertTrue(os.path.isfile(desktop))

    # removal-phase interaction --------------------------------------------

    def test_entry_removed_this_run_is_skipped_in_icon_phase(self):
        # A stale entry is removed this run; its icon is not touched.
        appimage = os.path.join(self.managed_dir, 'gone.appimage')
        desktop = os.path.join(self.applications_dir, 'stale.desktop')
        Path(desktop).write_text(f'''[Desktop Entry]
Name=Stale App
Exec=env DESKTOPINTEGRATION=1 {appimage}
TryExec={appimage}
Icon={os.path.join(self.managed_dir, ".icons", "stale.png")}
Type=Application
Terminal=false
''')
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'cleaned')
        self.assertFalse(os.path.exists(desktop))
        verdict = self._verdict_for(doc, 'stale')
        self.assertEqual(verdict['verdict'], 'skipped-removed')

    def test_entry_owned_by_live_update_is_skipped(self):
        appimage, desktop, icon = self._recorded_entry()
        Path(icon).unlink()  # make the icon worth fixing — it must not be
        doc = {
            'schema_version': jobs.JOB_SCHEMA_VERSION,
            'desktop_id': 'fakeapp.desktop',
            'phase': 'downloading',
            'pid': os.getpid(),
            'heartbeat': time.time(),
        }
        jobs.write_job('fakeapp.desktop', doc)
        desktop_bytes_before = Path(desktop).read_bytes()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        # the entry is not removed, not re-pointed, not restored
        self.assertEqual(doc['result'], 'skipped')
        self.assertTrue(os.path.isfile(desktop))
        self.assertFalse(os.path.exists(icon))
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'skipped-update')
        self.assertEqual(Path(desktop).read_bytes(), desktop_bytes_before)


class CleanMenuEntriesTests(FakeXDGTestCase):
    """The entry-point re-point phase of --clean-menu.

    A plugin-owned entry whose Exec names a stale plugin backend (the
    plugin was renamed or moved after the entry was written) is rebuilt
    from the current backend through the ONE launch builder, keeping the
    entry's own env variables, arguments and image path; any [Desktop
    Action] Exec that parses as a stale entry point is re-pointed the
    same way (no env prefix), and every other key is preserved byte for
    byte. Healthy entries come out untouched; legacy raw-image Execs
    are never re-pointed. Entries the scan is removing, a live update
    job owns, or whose ownership cannot be proven are left entirely
    alone.
    """

    def setUp(self):
        super().setUp()
        os.makedirs(self.applications_dir, exist_ok=True)

    # helpers ------------------------------------------------------------

    def _appimage(self, name='fakeapp.appimage'):
        path = os.path.join(self.managed_dir, name)
        os.makedirs(self.managed_dir, exist_ok=True)
        if not os.path.isfile(path):
            Path(path).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        return path

    def _stale_backend_dir(self):
        return os.path.join(self.sandbox, 'stale-backend')

    def _entry_point_entry(self, desktop_name='fakeapp', app_name='Fake App',
                          stale_dir=None, args=None, env_variables=None,
                          actions=None, other_keys=None, record=True):
        """Write a recorded entry whose Exec points at a stale backend.

        `actions` is a list of (action_id, exec_text) pairs; `other_keys`
        is a list of (key, value) lines written into the main section.
        Returns (appimage, desktop)."""
        stale_dir = stale_dir or self._stale_backend_dir()
        appimage = self._appimage(desktop_name + '.appimage')
        env_variables = ([launch.DESKTOPINTEGRATION_ENV]
                         if env_variables is None else env_variables)
        exec_text = launch.entry_point_exec_text(
            stale_dir, appimage, args or [], env_variables=env_variables)
        desktop = os.path.join(self.applications_dir,
                               desktop_name + '.desktop')
        icon = os.path.join(self.managed_dir, '.icons', desktop_name + '.png')
        os.makedirs(os.path.dirname(icon), exist_ok=True)
        Path(icon).write_bytes(build_png())
        lines = ['[Desktop Entry]',
                 f'Name={app_name}',
                 f'Exec={exec_text}',
                 f'TryExec={appimage}',
                 f'Icon={icon}',
                 'Type=Application',
                 'Terminal=false',
                 'X-AppImage-Version=1.0']
        for key, value in (other_keys or []):
            lines.append(f'{key}={value}')
        for action_id, action_exec in (actions or []):
            lines.append(f'[Desktop Action {action_id}]')
            lines.append(f'Exec={action_exec}')
        Path(desktop).write_text('\n'.join(lines) + '\n')
        if record:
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
        return appimage, desktop

    def _current_backend_entry(self, desktop_name='fakeapp', app_name='Fake App',
                               args=None, env_variables=None, actions=None,
                               other_keys=None, record=True):
        """Write a recorded entry whose Exec points at the CURRENT backend."""
        appimage = self._appimage(desktop_name + '.appimage')
        env_variables = ([launch.DESKTOPINTEGRATION_ENV]
                         if env_variables is None else env_variables)
        exec_text = launch.entry_point_exec_text(
            backend_dir(), appimage, args or [], env_variables=env_variables)
        desktop = os.path.join(self.applications_dir,
                               desktop_name + '.desktop')
        icon = os.path.join(self.managed_dir, '.icons', desktop_name + '.png')
        os.makedirs(os.path.dirname(icon), exist_ok=True)
        Path(icon).write_bytes(build_png())
        lines = ['[Desktop Entry]',
                 f'Name={app_name}',
                 f'Exec={exec_text}',
                 f'TryExec={appimage}',
                 f'Icon={icon}',
                 'Type=Application',
                 'Terminal=false',
                 'X-AppImage-Version=1.0']
        for key, value in (other_keys or []):
            lines.append(f'{key}={value}')
        for action_id, action_exec in (actions or []):
            lines.append(f'[Desktop Action {action_id}]')
            lines.append(f'Exec={action_exec}')
        Path(desktop).write_text('\n'.join(lines) + '\n')
        if record:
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
        return appimage, desktop

    def _verdict_for(self, doc, stem):
        for v in doc['entries']:
            if v['stem'] == stem:
                return v
        self.fail(f'no entry verdict for {stem}')

    def _record(self):
        records = [rec for _section, rec in Config.iter_app_records()]
        self.assertEqual(len(records), 1)
        return records[0]

    def _desktop_exec(self, path):
        return DesktopEntry(path=path).Exec

    # stale recorded entry is re-pointed --------------------------------

    def test_stale_recorded_entry_is_repointed(self):
        appimage, desktop = self._entry_point_entry()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'cleaned')
        self.assertIn('Re-pointed 1 menu entry at the current plugin backend',
                      doc['message'])
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'repaired')
        new_exec = launch.entry_point_exec_text(
            backend_dir(), appimage, [],
            env_variables=[launch.DESKTOPINTEGRATION_ENV])
        self.assertEqual(self._desktop_exec(desktop), new_exec)
        self.assertEqual(self._record()['launch_backend_dir'], backend_dir())
        # everything but Exec is preserved
        entry = DesktopEntry(path=desktop)
        self.assertEqual(entry.getName(), 'Fake App')
        self.assertEqual(entry.get('X-AppImage-Version'), '1.0')
        self.assertEqual(entry.getTryExec(), appimage)

    def test_stale_entry_preserves_env_variables_and_arguments(self):
        appimage, desktop = self._entry_point_entry(
            args=['--foo', '--bar'],
            env_variables=['DESKTOPINTEGRATION=1', 'LIBGL_ALWAYS_SOFTWARE=1'])
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'repaired')
        new_exec = launch.entry_point_exec_text(
            backend_dir(), appimage, ['--foo', '--bar'],
            env_variables=['DESKTOPINTEGRATION=1', 'LIBGL_ALWAYS_SOFTWARE=1'])
        self.assertEqual(self._desktop_exec(desktop), new_exec)

    def test_stale_entry_keeps_other_keys(self):
        appimage, desktop = self._entry_point_entry(
            other_keys=[('Comment', 'A hand-written line'),
                        ('MimeType', 'application/vnd.fake')])
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        entry = DesktopEntry(path=desktop)
        self.assertEqual(entry.get('Comment'), 'A hand-written line')
        self.assertEqual(entry.get('MimeType'), 'application/vnd.fake')

    def test_stale_entry_rewrites_tracked_desktop_actions(self):
        # A stale [Desktop Action] Exec parses back through the shared
        # token walk; it is rebuilt with no env prefix (the install path
        # writes actions that way).
        stale = self._stale_backend_dir()
        appimage = self._appimage('fakeapp.appimage')
        action_exec = launch.entry_point_exec_text(
            stale, appimage, ['--quit'], env_variables=['DESKTOPINTEGRATION=1'])
        appimage, desktop = self._entry_point_entry(
            actions=[('Play', action_exec)])
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'repaired')
        actions = DesktopEntry(path=desktop).Actions
        self.assertIn('Play', actions)
        new_action_exec = actions['Play'].Exec
        self.assertNotIn(stale, new_action_exec)
        self.assertNotIn('DESKTOPINTEGRATION', new_action_exec)
        parsed = launch.parse_entry_point_exec(new_action_exec)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed['image_path'], appimage)
        self.assertEqual(parsed['arguments'], ['--quit'])
        self.assertEqual(parsed['env_variables'], [])
        self.assertEqual(launch.entry_point_script_dir(new_action_exec),
                         backend_dir())

    def test_stale_entry_action_without_env_prefix_is_rewritten(self):
        # The install path writes action Execs with NO env prefix; a
        # stale action written that way must be rebuilt identically.
        stale = self._stale_backend_dir()
        action_exec = launch.entry_point_exec_text(
            stale, self._appimage('fakeapp.appimage'), [],
            env_variables=[])
        appimage, desktop = self._entry_point_entry(
            actions=[('Run', action_exec)])
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        actions = DesktopEntry(path=desktop).Actions
        new_exec = actions['Run'].Exec
        self.assertNotIn(stale, new_exec)
        self.assertFalse(new_exec.startswith('env '))
        parsed = launch.parse_entry_point_exec(new_exec)
        self.assertEqual(parsed['image_path'], appimage)
        self.assertEqual(parsed['env_variables'], [])

    def test_legacy_raw_action_exec_is_left_alone(self):
        # A raw action Exec (e.g. Exec=alacritty) is not an entry point
        # and is never re-pointed.
        stale = self._stale_backend_dir()
        appimage, desktop = self._entry_point_entry(
            actions=[('Play', 'steam --play fakeapp')])
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        actions = DesktopEntry(path=desktop).Actions
        self.assertEqual(actions['Play'].Exec, 'steam --play fakeapp')

    def test_stale_unrecorded_in_folder_entry_is_repointed(self):
        # No apps.ini record, but the AppImage is inside the managed
        # folder: still plugin-owned, still re-pointed.
        appimage, desktop = self._entry_point_entry(record=False)
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'repaired')
        self.assertEqual(self._desktop_exec(desktop),
                         launch.entry_point_exec_text(
                             backend_dir(), appimage, [],
                             env_variables=[launch.DESKTOPINTEGRATION_ENV]))

    # current entry is left alone ------------------------------------------

    def test_current_entry_is_untouched(self):
        appimage, desktop = self._current_backend_entry()
        before = Path(desktop).read_bytes()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'present')
        self.assertEqual(Path(desktop).read_bytes(), before)

    def test_current_entry_with_current_action_exec_is_untouched(self):
        # The action points at the current backend with NO stale dir:
        # even if its env prefix differs, a current-dir action is left
        # alone (the main Exec rebuild is what the fix does).
        current_action_exec = launch.entry_point_exec_text(
            backend_dir(), self._appimage('fakeapp.appimage'), [],
            env_variables=['DESKTOPINTEGRATION=1'])
        appimage, desktop = self._current_backend_entry(
            actions=[('Play', current_action_exec)])
        before = Path(desktop).read_bytes()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'present')
        self.assertEqual(Path(desktop).read_bytes(), before)

    # exclusions ------------------------------------------------------------

    def test_legacy_raw_image_entry_is_left_alone(self):
        # The pre-integration shape: no entry point at all. Never re-pointed.
        appimage = self._appimage()
        icon = os.path.join(self.managed_dir, '.icons', 'fakeapp.png')
        os.makedirs(os.path.dirname(icon), exist_ok=True)
        Path(icon).write_bytes(build_png())
        desktop = os.path.join(self.applications_dir, 'fakeapp.desktop')
        Path(desktop).write_text(f'''[Desktop Entry]
Name=Fake App
Exec=env DESKTOPINTEGRATION=1 {appimage}
TryExec={appimage}
Icon={icon}
Type=Application
Terminal=false
X-AppImage-Version=1.0
''')
        before = Path(desktop).read_bytes()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'present')
        self.assertEqual(Path(desktop).read_bytes(), before)

    def test_entry_removed_this_run_is_skipped_in_entry_phase(self):
        # Stale entry removed this run: never re-pointed, just reported.
        desktop = os.path.join(self.applications_dir, 'stale.desktop')
        appimage = os.path.join(self.managed_dir, 'gone.appimage')
        Path(desktop).write_text(f'''[Desktop Entry]
Name=Stale App
Exec=env DESKTOPINTEGRATION=1 {appimage}
TryExec={appimage}
Icon={os.path.join(self.managed_dir, ".icons", "stale.png")}
Type=Application
Terminal=false
''')
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        self.assertFalse(os.path.exists(desktop))
        verdict = self._verdict_for(doc, 'stale')
        self.assertEqual(verdict['verdict'], 'skipped-removed')

    def test_entry_owned_by_live_update_is_skipped(self):
        appimage, desktop = self._entry_point_entry()
        doc_job = {
            'schema_version': jobs.JOB_SCHEMA_VERSION,
            'desktop_id': 'fakeapp.desktop',
            'phase': 'downloading',
            'pid': os.getpid(),
            'heartbeat': time.time(),
        }
        jobs.write_job('fakeapp.desktop', doc_job)
        before = Path(desktop).read_bytes()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'fakeapp')
        self.assertEqual(verdict['verdict'], 'skipped-update')
        self.assertTrue(os.path.isfile(desktop))
        self.assertEqual(Path(desktop).read_bytes(), before)

    def test_entry_with_unprovable_ownership_is_skipped_user(self):
        # A plugin-flavored entry with no target and no record: ownership
        # cannot be proven.
        desktop = os.path.join(self.applications_dir, 'marker.desktop')
        Path(desktop).write_text('''[Desktop Entry]
Name=Marker App
Exec=/usr/bin/marker
X-AppImage-Name=Marker App
Type=Application
Terminal=false
''')
        before = Path(desktop).read_bytes()
        proc = self.run_cli('--clean-menu', '--yes', '--json')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        doc = _last_json(proc.stdout)
        verdict = self._verdict_for(doc, 'marker')
        self.assertEqual(verdict['verdict'], 'skipped-user')
        self.assertEqual(Path(desktop).read_bytes(), before)


class RefreshMenuNamesTests(FakeXDGTestCase):
    """End-to-end CLI tests for --refresh-menu-names: the toggle of
    include_version_in_menu re-writes every installed entry's Name."""

    def setUp(self):
        super().setUp()
        os.makedirs(self.applications_dir, exist_ok=True)
        os.makedirs(self.managed_dir, exist_ok=True)

    # ------------------------------------------------------------------ helpers

    def _write_settings(self, flag):
        config_dir = os.path.join(self.config_home,
                                  'io.github.jeffsauer.appetizer')
        os.makedirs(config_dir, exist_ok=True)
        with open(os.path.join(config_dir, 'settings.json'), 'w') as f:
            json.dump({'include_version_in_menu': flag}, f)

    def _appimage(self, name='fakeapp.appimage'):
        path = os.path.join(self.managed_dir, name)
        if not os.path.isfile(path):
            Path(path).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02padding')
        return path

    def _entry(self, filename, name, version='1.0', appimage=None,
               comment='A comment that must survive'):
        appimage = appimage if appimage is not None else self._appimage()
        path = os.path.join(self.applications_dir, filename)
        lines = ['[Desktop Entry]', f'Name={name}',
                 f'Comment={comment}',
                 f'Exec=env DESKTOPINTEGRATION=1 {appimage}',
                 f'TryExec={appimage}',
                 'Type=Application', 'Terminal=false']
        if version is not None:
            lines.append(f'X-AppImage-Version={version}')
        Path(path).write_text('\n'.join(lines) + '\n')
        return path

    def _name_of(self, path):
        return DesktopEntry(path=path).getName()

    def _applications_text(self):
        return {os.path.join(self.applications_dir, p):
                Path(os.path.join(self.applications_dir, p)).read_text()
                for p in sorted(os.listdir(self.applications_dir))}

    def _refresh(self, *extra):
        proc = self.run_cli('--refresh-menu-names', '--json', *extra)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return _last_json(proc.stdout)

    # ------------------------------------------------------------------ tests

    def test_default_strips_the_suffix_from_a_version_suffixed_entry(self):
        entry = self._entry('fakeapp.desktop', 'Fake App (1.0)')
        doc = self._refresh()
        self.assertEqual(doc['include_version_in_menu'], False)
        self.assertEqual(doc['result'], 'refreshed')
        self.assertEqual(self._name_of(entry), 'Fake App')
        self.assertEqual(doc['refreshed'][0]['name'], 'Fake App')

    def test_default_strips_a_stale_md5_hash_suffix(self):
        entry = self._entry('fakeapp.desktop', 'Fake App (77efdf)')
        doc = self._refresh()
        self.assertEqual(self._name_of(entry), 'Fake App')
        self.assertEqual(doc['result'], 'refreshed')

    def test_on_adds_the_suffix_to_a_plain_entry(self):
        self._write_settings(True)
        entry = self._entry('fakeapp.desktop', 'Fake App')
        doc = self._refresh()
        self.assertEqual(doc['include_version_in_menu'], True)
        self.assertEqual(doc['result'], 'refreshed')
        self.assertEqual(self._name_of(entry), 'Fake App (1.0)')

    def test_on_leaves_a_versionless_entry_alone(self):
        self._write_settings(True)
        entry = self._entry('fakeapp.desktop', 'Fake App', version=None)
        doc = self._refresh()
        self.assertEqual(self._name_of(entry), 'Fake App')
        self.assertEqual(doc['result'], 'unchanged')
        self.assertEqual(doc['refreshed'], [])

    def test_on_leaves_a_matching_entry_alone(self):
        self._write_settings(True)
        entry = self._entry('fakeapp.desktop', 'Fake App (1.0)')
        doc = self._refresh()
        self.assertEqual(self._name_of(entry), 'Fake App (1.0)')
        self.assertEqual(doc['result'], 'unchanged')
        self.assertEqual(doc['unchanged'], 1)

    def test_off_leaves_a_non_removable_parenthetical_alone(self):
        entry = self._entry('fakeapp.desktop', 'Fake App (Beta)')
        doc = self._refresh()
        self.assertEqual(self._name_of(entry), 'Fake App (Beta)')
        self.assertEqual(doc['result'], 'unchanged')

    def test_off_leaves_a_parenthetical_matching_a_different_version_alone(self):
        # A hand-written entry whose " (x.y.z)" suffix does not match the
        # version recorded in the file is not the plugin's suffix and is
        # never rewritten.
        entry = self._entry('fakeapp.desktop', 'Fake App (2.0)', version='1.0')
        doc = self._refresh()
        self.assertEqual(self._name_of(entry), 'Fake App (2.0)')
        self.assertEqual(doc['result'], 'unchanged')

    def test_other_fields_and_apps_ini_are_never_touched(self):
        entry = self._entry('fakeapp.desktop', 'Fake App (1.0)', comment='Keep me')
        apps_ini = os.path.join(self.config_home,
                                'io.github.jeffsauer.appetizer',
                                'apps.ini')
        before_ini = None
        if os.path.isfile(apps_ini):
            with open(apps_ini, 'r', encoding='utf-8') as f:
                before_ini = f.read()
        before = self._applications_text()

        self._refresh()

        after = self._applications_text()
        self.assertEqual(self._name_of(entry), 'Fake App')
        # Every other field (Exec/TryExec/Comment/Version) survives.
        rewritten = after[entry]
        self.assertIn('Comment=Keep me', rewritten)
        self.assertIn('X-AppImage-Version=1.0', rewritten)
        self.assertIn('Exec=', rewritten)
        self.assertIn('TryExec=', rewritten)
        if before_ini is not None:
            with open(apps_ini, 'r', encoding='utf-8') as f:
                self.assertEqual(f.read(), before_ini)

    def test_missing_appimage_entry_is_untouched(self):
        # Not installable through the listing (the AppImage is gone), so the
        # entry is neither refreshed nor removed.
        appimage = os.path.join(self.managed_dir, 'gone.appimage')
        entry = self._entry('stale.desktop', 'Fake App (1.0)', appimage=appimage)
        doc = self._refresh()
        self.assertEqual(doc['result'], 'unchanged')
        self.assertEqual(self._name_of(entry), 'Fake App (1.0)')

    def test_out_of_folder_entry_is_untouched(self):
        outside = os.path.join(self.home, 'elsewhere', 'demo.appimage')
        os.makedirs(os.path.dirname(outside), exist_ok=True)
        Path(outside).write_bytes(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02')
        entry = self._entry('outside.desktop', 'Outside App (1.0)',
                            appimage=outside)
        doc = self._refresh()
        self.assertEqual(self._name_of(entry), 'Outside App (1.0)')
        self.assertEqual(doc['result'], 'unchanged')

    def test_unknown_option_is_refused(self):
        proc = self.run_cli('--refresh-menu-names', '--bogus', '--json')
        self.assertEqual(proc.returncode, 2)
        doc = _last_json(proc.stdout)
        self.assertEqual(doc['result'], 'error')

    def test_plain_output_says_something_useful(self):
        entry = self._entry('fakeapp.desktop', 'Fake App (1.0)')
        proc = self.run_cli('--refresh-menu-names')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('1 menu entry', proc.stdout)
        self.assertEqual(self._name_of(entry), 'Fake App')


class IconNeverRaisesTests(FakeXDGTestCase):
    """The icons pass is additive and runs inside the automatic flows
    (first run, integrate): it must never raise, wherever an entry or
    the tree is broken."""

    def setUp(self):
        super().setUp()
        os.makedirs(self.applications_dir, exist_ok=True)

    def test_corrupt_entry_is_a_reported_error_not_a_crash(self):
        import appetizer.commands.verify_menu as vm
        missing = os.path.join(self.managed_dir, 'ghost.appimage')
        verdicts, actions = vm._plan_icons(
            [{'name': 'Broken'},
             {'path': os.path.join(self.applications_dir, 'ghost.desktop'),
              'name': 'NoAppImage',
              'execTarget': missing,
              'kind': 'plugin', 'in_managed': True}],
            set(), {}, [])
        self.assertEqual(len(verdicts), 2)
        self.assertEqual(len(actions), 2)
        # The corrupt entry degrades to a reported error verdict — and
        # the well-formed entry still plans.
        self.assertEqual(verdicts[0]['verdict'], 'error')
        self.assertEqual(verdicts[0]['desktop_file_path'], '')
        self.assertEqual(actions[0], None)
        self.assertEqual(verdicts[1]['verdict'], 'error')
        self.assertIn('missing on disk', verdicts[1]['error'])
        self.assertEqual(actions[1], None)

    def test_plan_stage_exception_degrades_to_empty_result(self):
        from unittest.mock import patch
        import appetizer.commands.verify_menu as vm
        with patch('appetizer.commands.verify_menu._plan_icons',
                   side_effect=RuntimeError('boom')):
            self.assertEqual(vm.icons_for_menu(), [])

    def test_collect_stage_exception_degrades_to_empty_result(self):
        from unittest.mock import patch
        import appetizer.commands.verify_menu as vm
        with patch('appetizer.commands.verify_menu._collect_entries',
                   side_effect=RuntimeError('boom')):
            self.assertEqual(vm.icons_for_menu(), [])
