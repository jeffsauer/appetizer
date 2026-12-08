# constants.py — application constants.
#
# Derived from GearLever (c) mijorus, GPL-3.0.
# Managed-folder and desktop-file defaults mirror GearLever's GSettings
# schema (data/it.mijorus.gearlever.gschema.xml).

import os

APP_ID = 'io.github.jeffsauer.appetizer'
APP_NAME = 'Appetizer'

# A deliberate local default: Omarchy's app folder. GearLever defaults
# to ~/AppImages; this plugin prefers ~/Applications so AppImages live
# beside regular applications.
DEFAULT_APPIMAGES_FOLDER = '~/Applications'

# Desktop-menu display rule. Off by default: the launcher shows the app's
# plain name — the version is printed by the panel row itself, and an
# embedded X-AppImage-Version has no business in the menu's Name.
DEFAULT_INCLUDE_VERSION_IN_MENU = False

# Background update checks: disabled by default — the service stays
# quiet until the user turns them on. When enabled, the first check runs
# 5 minutes after the service starts, then every 25 hours.
DEFAULT_UPDATE_CHECK_ENABLED = False
DEFAULT_UPDATE_CHECK_INTERVAL = 1500
DEFAULT_UPDATE_CHECK_DELAY = 5

# update-check scheduling bounds enforced by --set-setting: 15 minutes is
# the floor, the fastest sensible manual-refresh cadence.
MIN_UPDATE_CHECK_INTERVAL = 15

BACKEND_VERSION = '0.4.2'

JSON_SCHEMA_VERSION = 1


def backend_dir() -> str:
    """The absolute path of the running plugin's backend directory (the
    one holding main.py), derived from this module's __file__, never from
    a recorded value. Desktop entries launched through the scale-aware
    entry point are re-pointed here whenever the recorded directory stops
    matching."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def home_dir() -> str:
    return os.path.expanduser('~')


def xdg_data_home() -> str:
    """Respect $XDG_DATA_HOME (default ~/.local/share).

    GearLever hard-codes ~/.local/share; honouring XDG_DATA_HOME is a
    deliberate deviation so tests and sandboxes can isolate the backend."""
    value = os.environ.get('XDG_DATA_HOME')
    if value:
        return os.path.abspath(os.path.expanduser(value))
    return os.path.join(home_dir(), '.local', 'share')


def xdg_config_home() -> str:
    """Respect $XDG_CONFIG_HOME (default ~/.config)."""
    value = os.environ.get('XDG_CONFIG_HOME')
    if value:
        return os.path.abspath(os.path.expanduser(value))
    return os.path.join(home_dir(), '.config')


def xdg_state_home() -> str:
    """Respect $XDG_STATE_HOME (default ~/.local/state). Hosts the
    plugin's volatile state (background job documents and their logs)."""
    value = os.environ.get('XDG_STATE_HOME')
    if value:
        return os.path.abspath(os.path.expanduser(value))
    return os.path.join(home_dir(), '.local', 'state')


def process_environment() -> dict:
    """The caller's process environment (`os.environ`), the launch
    handover's base map: the image is exec'd with the caller's variables
    plus GDK_SCALE only when the compositor query proved a different
    focused-monitor factor. This is a hand-over, never a trust boundary.
    Tests patch this seam."""
    return os.environ


def user_applications_dir() -> str:
    return os.path.join(xdg_data_home(), 'applications')


def plugin_config_dir() -> str:
    return os.path.join(xdg_config_home(), APP_ID)


def plugin_state_dir() -> str:
    return os.path.join(xdg_state_home(), APP_ID)


def settings_path() -> str:
    return os.path.join(plugin_config_dir(), 'settings.json')


def app_config_path() -> str:
    return os.path.join(plugin_config_dir(), 'apps.ini')
