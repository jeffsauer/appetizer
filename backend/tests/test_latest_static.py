# test_latest_static.py — LatestStaticUpdater: discovering the current
# download URL on a landing page that publishes only the newest build
# (a plain static host with no release API).
#
# Test suite written for this plugin. Released under the GNU GPL-3.0 — see
# the repo's LICENSE for terms.

import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from helpers import FakeXDGTestCase, FixtureHTTPServer


def _last_json(out):
    """The result document of a --json run: the last stdout line.
    A --json sync also emits progress documents ahead of it, so callers
    read the last line, never the whole stream."""
    return json.loads(out.splitlines()[-1])


from appetizer import cli, net
from appetizer.ini_config import Config
from appetizer.updaters import (LatestStaticUpdater, UpdateManagerChecker,
                                      UpdateError)


def _page(hrefs):
    """A minimal landing page carrying exactly the given hrefs."""
    return ('<!doctype html><html><body><h1>tools</h1>' + ''.join(
        f'<a href="{href}">download</a>' for href in hrefs) +
        '</body></html>').encode()


class _FakeElement(mock.Mock):
    """A stand-in element with a real file path on disk."""

    def __init__(self, path):
        super().__init__()
        self.file_path = path
        self.desktop_file_path = '/tmp/fake.desktop'
        self.name = 'Fake App'


class LatestStaticConfigTests(unittest.TestCase):
    """Pure config/verification surface, no network."""

    def test_config_template_exposes_homepage_and_pattern(self):
        self.assertEqual(
            LatestStaticUpdater(mock.Mock()).config_template(),
            {'homepage': '', 'pattern': ''})

    def test_validate_config_requires_a_https_homepage(self):
        manager = LatestStaticUpdater(_FakeElement('/tmp/x.appimage'))
        with self.assertRaises(UpdateError):
            manager.validate_config({'homepage': 'http://tmog.org',
                                     'pattern': 'TaskManagerOG-*'})
        with self.assertRaises(UpdateError):
            manager.validate_config({'homepage': '',
                                     'pattern': 'TaskManagerOG-*'})
        with self.assertRaises(UpdateError):
            manager.validate_config({'homepage': 'not-a-url',
                                     'pattern': 'TaskManagerOG-*'})

    def test_validate_config_requires_a_pattern(self):
        manager = LatestStaticUpdater(_FakeElement('/tmp/x.appimage'))
        with self.assertRaises(UpdateError):
            manager.validate_config({'homepage': 'https://tmog.org',
                                     'pattern': ''})
        with self.assertRaises(UpdateError):
            manager.validate_config({'homepage': 'https://tmog.org',
                                     'pattern': '   '})
        manager.validate_config({'homepage': 'https://tmog.org',
                                  'pattern': 'TaskManagerOG-*-x86_64.AppImage'})

    def test_verification_method_is_size_only(self):
        manager = LatestStaticUpdater(_FakeElement('/tmp/x.appimage'))
        self.assertEqual(manager.verification_method(), 'size')

    def test_no_verdict_before_a_check_runs(self):
        manager = LatestStaticUpdater(_FakeElement('/tmp/x.appimage'))
        self.assertIsNone(manager.installable())

    def test_a_size_only_source_is_reported_not_installable(self):
        manager = LatestStaticUpdater(_FakeElement('/tmp/x.appimage'))
        manager.checked = True
        self.assertIs(manager.installable(), False)

    def test_download_refuses_an_unverified_artifact(self):
        manager = LatestStaticUpdater(_FakeElement('/tmp/x.appimage'))
        with self.assertRaises(UpdateError) as caught:
            manager.download('/tmp')
        self.assertIn('refusing to install an unverified artifact',
                      str(caught.exception))

    def test_checker_lists_it_in_the_model_family(self):
        names = [m.name for m in UpdateManagerChecker.get_models()]
        self.assertIn('LatestStaticUpdater', names)


class LatestStaticLoopbackTestCase(FakeXDGTestCase):
    """Sandbox + the loopback transport seam open for the test's duration."""

    def setUp(self):
        super().setUp()
        seam = mock.patch.object(net, '_ALLOW_LOCAL_FOR_TESTS', True)
        seam.start()
        self.addCleanup(seam.stop)

    def _elf_file(self, size=18):
        path = os.path.join(self.sandbox, 'fake.appimage')
        with open(path, 'wb') as f:
            f.write(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02' + b'A' * (size - 11))
        return path

    def _manager(self, routes, name='fake.appimage', pattern='TaskManagerOG-*',
                 arch='x86_64', size=18):
        """A discovered-source manager against a fixture server."""
        server = FixtureHTTPServer(routes)
        self.addCleanup(server.close)
        local = os.path.join(self.sandbox, name)
        with open(local, 'wb') as f:
            f.write(b'\x7fELF\x02\x01\x01\x00\x41\x49\x02' + b'A' * (size - 11))
        manager = LatestStaticUpdater(_FakeElement(local))
        manager.system_arch = arch
        manager.get_config = lambda: {
            'homepage': server.url('/'),
            'pattern': pattern,
        }
        return manager, server


class LatestStaticDiscoveryTests(LatestStaticLoopbackTestCase):
    """Discovery + size verdicts against a loopback fixture server."""

    def test_matching_link_and_size_mismatch_is_an_update(self):
        manager, _server = self._manager({
            '/': (200, {}, _page(['/downloads/TaskManagerOG-1.1.1-x86_64.AppImage'])),
            '/downloads/TaskManagerOG-1.1.1-x86_64.AppImage': (200, {}, b'B' * 5000),
        })
        self.assertIs(manager.is_update_available(), True)
        self.assertEqual(manager.download_size, 5000)

    def test_matching_link_and_same_size_is_up_to_date(self):
        manager, _server = self._manager({
            '/': (200, {}, _page(['/downloads/TaskManagerOG-1.1.1-x86_64.AppImage'])),
            '/downloads/TaskManagerOG-1.1.1-x86_64.AppImage': (200, {}, b'B' * 18),
        })
        self.assertIs(manager.is_update_available(), False)
        self.assertEqual(manager.download_size, 18)

    def test_pattern_is_matched_against_the_filename_not_the_href(self):
        # an anchored glob does not match a nested path — the basename must do
        manager, _server = self._manager({
            '/': (200, {}, _page(['/releases/2026/TaskManagerOG-1.1.1-x86_64.AppImage'])),
            '/releases/2026/TaskManagerOG-1.1.1-x86_64.AppImage': (200, {}, b'B' * 5000),
        }, pattern='TaskManagerOG-*-x86_64.AppImage')
        self.assertIs(manager.is_update_available(), True)

    def test_no_matching_link_is_unknown_not_current(self):
        manager, _server = self._manager({
            '/': (200, {}, _page(['/downloads/Other-1.0-x86_64.AppImage'])),
        })
        self.assertIsNone(manager.is_update_available())

    def test_unparseable_page_is_unknown(self):
        manager, _server = self._manager({
            '/': (200, {}, b'<html><body>no anchors at all'),
        })
        self.assertIsNone(manager.is_update_available())

    def test_unreachable_homepage_is_unknown(self):
        # no routes at all and a closed server: the fetch must degrade to None
        server = FixtureHTTPServer({})
        server.close()
        manager = LatestStaticUpdater(_FakeElement(self._elf_file()))
        manager.get_config = lambda: {
            'homepage': server.url('/'),
            'pattern': 'TaskManagerOG-*',
        }
        self.assertIsNone(manager.is_update_available())

    def test_non_https_links_are_skipped(self):
        # even though the loopback seam allows http for the seam, a
        # non-http(s) scheme must never be followed
        manager, _server = self._manager({
            '/': (200, {}, _page(['ftp://tmog.org/TaskManagerOG-1.1.1-x86_64.AppImage'])),
        })
        self.assertIsNone(manager.is_update_available())

    def test_multiple_matching_links_prefer_the_local_arch(self):
        manager, _server = self._manager({
            '/': (200, {}, _page([
                '/downloads/TaskManagerOG-1.1.1-aarch64.AppImage',
                '/downloads/TaskManagerOG-1.1.1-x86_64.AppImage',
            ])),
            '/downloads/TaskManagerOG-1.1.1-aarch64.AppImage': (200, {}, b'B' * 100),
            '/downloads/TaskManagerOG-1.1.1-x86_64.AppImage': (200, {}, b'B' * 5000),
        }, pattern='TaskManagerOG-*-*.AppImage')
        self.assertIs(manager.is_update_available(), True)
        # the arch preference picked the x86_64 link's size
        self.assertEqual(manager.download_size, 5000)

    def test_a_foreign_arch_single_link_is_trusted_like_other_managers(self):
        # the arch preference exists to disambiguate several matches; a
        # single match is unambiguous, as in the release managers
        manager, _server = self._manager({
            '/': (200, {}, _page(['/downloads/TaskManagerOG-1.1.1-aarch64.AppImage'])),
            '/downloads/TaskManagerOG-1.1.1-aarch64.AppImage': (200, {}, b'B' * 5000),
        }, pattern='TaskManagerOG-*', arch='x86_64')
        self.assertIs(manager.is_update_available(), True)
        self.assertEqual(manager.download_size, 5000)

    def test_foreign_arch_only_links_among_several_are_unknown_not_first_match(self):
        # several matches, none matching the local arch: state unknown
        manager, _server = self._manager({
            '/': (200, {}, _page([
                '/downloads/TaskManagerOG-1.1.1-aarch64.AppImage',
                '/downloads/TaskManagerOG-1.1.2-arm64.AppImage',
            ])),
            '/downloads/TaskManagerOG-1.1.1-aarch64.AppImage': (200, {}, b'B' * 100),
            '/downloads/TaskManagerOG-1.1.2-arm64.AppImage': (200, {}, b'B' * 200),
        }, pattern='TaskManagerOG-*', arch='x86_64')
        self.assertIsNone(manager.is_update_available())

    def test_missing_local_file_is_not_an_update(self):
        manager = LatestStaticUpdater(_FakeElement('/tmp/definitely-not-here.appimage'))
        manager.get_config = lambda: {'homepage': 'https://tmog.org',
                                      'pattern': 'TaskManagerOG-*'}
        self.assertIs(manager.is_update_available(), False)

    def test_unverifiable_remote_is_unknown(self):
        # HEAD fails / no Content-Length -> state is unknown
        manager, _server = self._manager({
            '/': (200, {}, _page(['/downloads/TaskManagerOG-1.1.1-x86_64.AppImage'])),
            '/downloads/TaskManagerOG-1.1.1-x86_64.AppImage': (200, {'Content-Length': '0'}, b''),
        })
        # a zero-length body with an explicit Content-Length: 0 header
        # means the size could not be read
        self.assertIsNone(manager.is_update_available())


class LatestStaticCliTests(LatestStaticLoopbackTestCase):
    """The listing document, against a loopback server."""

    def _app_with_source(self, routes, path='/f.appimage'):
        self.install_fake_app()
        server = FixtureHTTPServer(routes)
        self.addCleanup(server.close)
        el = cli.appimage_provider.list_installed()[0]
        Config.set_app_update_config(el, 'LatestStaticUpdater', {
            'homepage': server.url('/'),
            'pattern': 'TaskManagerOG-*-x86_64.AppImage',
        })
        return el, server

    def test_a_latest_static_source_is_listed_as_size_only_and_not_installable(self):
        self._app_with_source({
            '/': (200, {}, _page(['/downloads/TaskManagerOG-1.1.1-x86_64.AppImage'])),
            '/downloads/TaskManagerOG-1.1.1-x86_64.AppImage': (200, {}, b'B' * 5000),
        })
        with mock.patch.object(net, 'check_internet', return_value=True):
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_list_updates(['--json'])
        self.assertEqual(code, 0, err.getvalue())
        app = _last_json(out.getvalue())['updates'][0]
        self.assertEqual(app['verification'], 'size')
        self.assertIs(app['installable'], False)
        # no version is invented from the filename
        self.assertIsNone(app['available_version'])


if __name__ == '__main__':
    unittest.main()
