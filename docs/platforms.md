# Platforms

Statspad runs on the PC whose stats and controls it shows. Windows and macOS are supported. The macOS adapters are covered by tests with
mocked system calls (`tests/test_platform.py`), and the hands-on checklist for a Mac is
[`docs/device-test-macos.md`](device-test-macos.md). Linux runs the server and the features that need no OS control.

Every native OS call lives in `statspad/platform/`: one adapter per OS (`windows.py`, `macos.py`, `other.py`) with
the same functions (`platform.features()` picks one by `sys.platform`), and the Windows backends they hand out
(`windows_pc.py`: volume, windows, clipboard; `windows_media.py`: the media session; `windows_input.py`: SendInput;
`windows_tts.py`: OneCore voices). The rest of `statspad/` is platform-neutral: it holds the rules (limits, bounds,
allowlists) and asks the adapter for a backend. `tests/test_platform.py` (PlatformBoundary) fails if winrt, comtypes,
pycaw, win32*, pyobjc (Quartz, AppKit…) or `ctypes.windll` / `wintypes` appear anywhere else. A module that can't run
on this OS shows greyed on the setup page with the reason, from its manifest's `platforms` and `needs` (see
`docs/modules.md`).

| Feature | Windows | macOS | Linux |
|---|---|---|---|
| System (CPU, memory, network, disks) | yes, psutil | yes, psutil | yes, psutil |
| GPU | NVIDIA (NVML), or LibreHardwareMonitor | no | NVIDIA (NVML), or LibreHardwareMonitor |
| Media (now playing, controls) | any app in the Windows media session | Spotify and Music, through AppleScript | no ("Not on this OS yet") |
| Volume and mute | yes, with output switching | yes, through AppleScript; no output switching | no |
| Remote (trackpad, typing) | yes, SendInput | yes, Quartz events; needs Accessibility permission | no |
| Macros | yes | yes; keys, typing and Lock need Accessibility permission | `"any"` macros; only web address and wait steps work |
| Lock PC | yes | yes, the system's Ctrl+Cmd+Q (needs Accessibility) | no |
| Windows (switcher) | yes | yes; window titles need Screen Recording permission, raising one window needs Accessibility | no |
| Clipboard | yes | yes, text only (NSPasteboard) | no |
| Battery: this PC (laptop) | yes | yes, `pmset` | no |
| Battery: wireless devices | yes | no | no |
| Weather, Calendar, To-dos, Markets, Clock | yes | yes | yes |
| Statsy | yes | yes (Piper voice for spoken replies) | yes (Piper voice) |
| Keychain (pairing keys, calendar link, API keys) | Windows Credential Manager | macOS Keychain (login keychain) for the calendar link and API keys; the pairing keys are in a private file in the data folder | Secret Service |
| Installer and tray app | `Statspad-Setup-X.Y.Z.exe` (NSIS, per user), tray icon | `.dmg`, menu bar icon | no: from source |
| Start at sign-in, installed app | HKCU `Run` value "Statspad" (tray menu or `statspad autostart on`) | LaunchAgent `~/Library/LaunchAgents/Statspad.plist` | - |
| Start at sign-in, from source | Task Scheduler task (`statspad autostart on`) | LaunchAgent `~/Library/LaunchAgents/statspad.plist` (`statspad autostart on`) | no |
| Background start, stop, status (`statspad start`) | yes | installed app: yes (tray); from source: no, use `statspad run` | no: use `statspad run` |
| Updates | tray *Check for updates*, signed (minisign) | the same | from source: git and uv |

The installed app is a small Tauri tray app (`desktop/`) that runs the server, a PyInstaller build of the same Python
code, as a child process. The OS adapters are the same either way.

## Macros on each OS

- **Platform field.** Every macro has `"platform"`: `"win"`, `"mac"` or `"any"`. An older entry without it counts as
  `"win"`, except media, volume and Lock entries, which count as `"any"` because they run on both (0.9.0 wrote them
  with no field on Macs too, so an updated Mac keeps them). A screen only shows the macros that run on this host. On
  Linux that means `"any"` macros only. Statsy is only offered the buttons this host runs; an id in
  `assistant.actions` for another OS's button is skipped, and an id that no entry has still stops the start.
- **Defaults per OS.** A fresh `config.json` gets the host's own default buttons: Windows keeps the bundled example
  (12 buttons), a Mac gets 10 Mac buttons, Linux 6. An existing config is never rewritten until the owner saves in
  the editor.
- **Editor.** Macros are edited only in the Statspad window on this PC. Every screen, an admin screen too, gets
  403 `local_only` from the editor routes and from `POST /setup/api/save` for buttons. Older entries that launch a
  program with a path and arguments stay read-only and are written back exactly as they were. Older hotkey, media,
  volume and lock entries become steps when the owner saves them. Before the editor's first save, the whole file is
  copied to `config.json.bak-macros`, which has the same protection as `config.json`.
- **No Ctrl-to-Cmd guessing.** In a `"mac"` macro, `cmd` is Command. In an `"any"` macro, a chord with the Win key
  is skipped on a Mac, while the other steps still run. An older `"any"` hotkey entry whose keys use the Win key is
  treated as a Windows button, and one using `cmd` as a Mac button: a Mac never shows or runs an old Win+L.
- **Why a run stops.** A run that stops on purpose returns a short reason, which the screen and the editor's Test
  show:
  - `budget`: more than 10 steps, more than 10 s in all, or a text step over 500 characters. The limits are checked
    on save and again while the macro runs.
  - `not for this OS`: a Win chord in an `"any"` macro on a Mac.
  - `accessibility`: macOS Accessibility permission is off. The screen says to allow Statspad in System Settings →
    Privacy & Security → Accessibility on the Mac.
- **Routes** (only from this PC, and only after setup is done; every screen gets 403):
  - `GET /setup/api/macros`: the macros, with `raw` (the entries as stored) and `defaults` (this OS's set).
  - `POST /setup/api/macros`: save.
  - `POST /setup/api/macros/test`: run one macro now. A failed run returns `reason` and `step`.
  - `GET /setup/api/accessibility`: whether the Accessibility and Screen Recording permissions are on (Mac).
  - `POST /setup/api/accessibility/open` with `{"pane": "accessibility" | "screen"}`: opens one of two fixed System
    Settings panes; any other pane gets 400 `bad_pane`.

## macOS details

- **Media** asks Spotify, then Music, through AppleScript (`osascript`). A player is only asked while `pgrep` finds it
  running, so Statspad never opens one. The first time, macOS asks whether the app running Statspad may control the
  player (Automation permission); until it's allowed, the tile shows nothing playing. Music by other apps (browsers)
  isn't shown: macOS has no public API for the system's Now Playing.
- **Volume** uses `get volume settings` and `set volume`. macOS has no AppleScript for choosing the output device,
  so the output list is empty.
- **Remote** posts Quartz events (`pyobjc-framework-Quartz`). Without Accessibility permission (System Settings →
  Privacy & Security → Accessibility, for the app that runs Statspad), the setup page shows Remote greyed with that
  reason; after allowing it, restart Statspad.
- **Who gets the permission.** With the app (`.dmg`), the grant should name Statspad, since its server runs inside
  the app bundle. From source, macOS gives Accessibility (Remote) and Automation (Media)
  to the Python program that runs Statspad, not to Statspad: any other script run later with the same Python, by the
  same user, could post keyboard and mouse events without a new prompt. Run it from an environment only it uses (the
  `.venv` that `uv sync` creates, through `uv run statspad`), and remove the grants when you don't use Remote or
  Media.
- **Start at sign-in** (from source; the app uses its own `Statspad.plist` that starts the menu bar app) writes a
  LaunchAgent that runs `statspad run` at sign-in in the user's own session
  (`RunAtLoad`; no `KeepAlive`, so macOS doesn't restart it after it quits), with the same data folder, config and
  port as the call, mode 0644, and loads it with `launchctl load -w`. `statspad autostart off` unloads a loaded job
  and deletes the file.
- **No success after a failure** (both platforms). Every autostart and task operation (query, create, delete, run,
  end, load, unload, print) ends as ok, absent (the OS itself said it isn't there: Task Scheduler's `ObjectNotFound`,
  or `launchctl print gui/<uid>/statspad` exiting 113, "not found") or failed with the reason. A denial, a timeout,
  output that can't be read and an unexpected exit code are failed, never absent, and every change is confirmed by
  asking again afterwards. launchd's state is read from `launchctl print`'s exit code only (0 loaded, 113 not found),
  never from `launchctl list`'s table. A plist is deleted only once launchd answered "not found"; otherwise it stays
  for a retry. On Windows the task is written with `Register-ScheduledTask -Force` and read back with
  `Get-ScheduledTask`: the action (program, arguments, folder) and the sign-in trigger (user, delay) must match what
  was written, or the change is failed. Only Ready or Disabled count as stopped. On failed, the CLI exits 1 and setup
  answers 502, both with the reason; `statspad stop` fails when the task's own copy can't be ended or the port list
  can't be read. `tests/test_task_results.py` injects each fault into each operation.
- **Packages:** `pyproject.toml` installs `pyobjc-framework-Quartz` and `pyobjc-framework-ApplicationServices` only on
  macOS (`sys_platform == 'darwin'`), and the Windows packages (winrt, pycaw, comtypes) only on Windows.
