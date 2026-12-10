# Appetizer

<img width="1535" height="849" alt="Appetizer screenshot" src="https://github.com/jeffsauer/appetizer/blob/f1ac2de0c80efb9f8ea399c5d775093168459cba/preview.png" />
"little portable bytes of software" — an opinionated AppImage manager plugin for Omarchy Linux.

## Attributions
Thanks and appreciation go to the following; without them this derivative work would not have happened:
- Original UX derived from: [AppImage for Omarchy](https://github.com/glasschan/appimage-for-omarchy/)
- UI icons are from [tabler-icons](https://github.com/tabler/tabler-icons)
- Backend AppImage processing derived from [GearLever](/https://github.com/mijorus/gearlever)
- DwarFS awareness from github user murilocb
- Inkling 2 Mini self hosted LLM for coding assistance

## Install
Simple standard method of installing:

```sh
omarchy plugin add https://github.com/jeffsauer/appetizer --enable
```

Update and removal also go through the shell:

```sh
omarchy plugin update io.github.jeffsauer.appetizer   # then: omarchy restart shell
omarchy plugin remove io.github.jeffsauer.appetizer
```

## TLDR;
- This plugin helps manage and organize AppImages and their entries in the desktop menus
- All AppImages for a user are consolidated into a single folder; ~/Applications by default
- Keeps desktop menus in sync with the AppImages installed
- Cleans up duplicate and/or fixing of broken desktop menu entries
- Provides for the optional background monitoring for AppImage updates
- Supports multiple sources: GitHub, GitLab, Codeberg, Forgejo, Static URLs, Filename wildcards, etc.
- No background daemon, uses Python stdlib only
- UX can be a modal dialog, or, a floating window that can be positioned and pinned to the desktop
- Supports both SquashFS and DwarFS based AppImages

## Convenient toolbar access to functions
- Integrate - Used to add a new application, conveniently shows current AppImages in ~/Downloads directory. When
an AppImage is selected, it will be moved into the default folder (as defined per the current user settings) and
integrated into the desktop apps menu.
- Refresh - Scans the default AppImage folder and integrates any applications that are missing from the desktop
apps menu. This is handy if the user has manually placed an application into the default folder outside of using
this plugin.
- Check Updates - When invoked, for each installed application it will scan for updates. When done, the user can
then choose to update specific applications, or all.
- Update All - If there are application updates available, all applications will be updated.
- Pin Panel - Changes panel from being modjal, to being pinned to the desktop and allows positioning with mouse.
- Clean Up - Used to remove duplicate and/or stale desktop app menu entries. Also removes menu entries that refer 
to AppImages not contained in the default folder.
- Settings - Can specify the location of the default AppImage folder, whether or not version numbers are included
as part of the application name in the desktop app menu, and if background update monitoring should be active.
- Show/Hide Status Log - Toggles visibility of the status log panel. It opens automatically when an AppImage is being integrated, or a refresh, update check, update-all batch or cleanup runs, so the status messages are visible as the action runs.


## License
- This derivative work is GPL-3
- GearLever is GPL-3
- Tabler-icons are MIT

## Requirements

- `python3` (the backend is standard-library only) — present on a normal
  Omarchy install. If it is missing, the panel offers a one-click,
  terminal-authorized install (see below); nothing is ever installed
  without that explicit okay.
- `notify-send` (libnotify) for the background-check desktop notification —
  present on Omarchy; a missing binary just means no notification, never
  a failure.
- `fuse2` (the `libfuse.so.2` shared library) to *launch* type-2
  AppImages — some systems ship without it. Managing AppImages never
  needs it: the backend reads metadata without executing anything. The
  installed listing carries a best-effort probe (`present` / `missing` /
  `unknown`); a launch failure while the probe says `missing` names the
  library in the banner as the most common cause — a text-only hint,
  never an install action.


