# Install

Statspad runs on the PC whose stats it shows. It runs on Windows and macOS; Linux runs the server without the OS
controls (see [platforms.md](platforms.md)).
The tablet or phone needs only a browser on the same network. On Android, Chrome can also install Statspad as an app
([how](../README.md#the-android-app)).

## Windows: the installer

1. Download `Statspad-Setup-X.Y.Z.exe` from the [latest release](https://github.com/Bkapk/statspad/releases/latest).
   Or, in PowerShell, `install.ps1` from the repository does the download, checks the SHA-256 against the
   release's `SHA256SUMS` and starts it. That check is an integrity check (the file arrived complete and
   unchanged); it isn't proof of who published it, since `SHA256SUMS` is downloaded from the same release.
2. Run it. It installs for your Windows user only (no admin) into `%LOCALAPPDATA%\Statspad`.
   - **"Windows protected your PC"** (SmartScreen): the installer isn't code-signed yet. Click **More info**, check
     that the app is `Statspad-Setup-X.Y.Z.exe`, then **Run anyway**. If you want to be sure it's the real file,
     compare `Get-FileHash Statspad-Setup-X.Y.Z.exe` with the release's `SHA256SUMS` (this catches a damaged
     download; it doesn't prove who published the file).
3. It asks whether Statspad should start when you sign in (Yes by default; change it any time in the tray menu).
4. On the last page, leave **Run Statspad** ticked: the Statspad icon appears in the notification area (by the clock;
   it may be under the ^ arrow), and the Statspad window opens on the setup page.

The installed app:

- **The Statspad window**: Overview, Devices, Pair, Health, Settings and About for this PC. A left click on the tray
  icon, the Start menu entry and the desktop shortcut open it, or bring it to the front; closing it only hides it
  (the server keeps running). Starting Statspad again while it runs shows the window; there is never a second copy.
- **Tray icon menu** (right click): Open Statspad, Open setup, Show pairing QR (in the window),
  Start/Stop server, Start at sign-in, Check for updates, Quit.
- **When setup finishes on this PC**, **Open Statspad** goes to the app page; **Open in browser instead** opens the
  same page in your browser instead, signed in for that tab (until 30 minutes without use, 8 hours at most). Neither
  asks for a pairing code: the code is only for
  screens. Later, `statspad page app` (or `statspad open` from source) opens it in the browser again.
- **`statspad` command**: the installer adds it to your PATH. Open a **new** terminal, then `statspad status`,
  `statspad pair`, `statspad setup` and the rest ([manual.md](manual.md)) work. `statspad start` / `stop` ask the tray
  app.
- **Start at sign-in** starts the tray app (hidden, no browser), which starts the server.

The firewall step below is still needed once.

## Windows: from source

You need Python 3.11 or newer and git. [uv](https://docs.astral.sh/uv/) is the easiest way to install the rest.

```
git clone https://github.com/Bkapk/statspad
cd statspad
uv sync
uv run statspad
```

`uv sync` installs the exact versions in `uv.lock` into a `.venv` folder inside the project, nothing system-wide.

### Without uv

```
py -3 -m venv .venv
.venv\Scripts\python -m pip install -e .
.venv\Scripts\statspad
```

On this path, use `.venv\Scripts\statspad` wherever the docs say `uv run statspad`.

### Firewall (one time)

The tablet can't reach the PC until Statspad is allowed in. Statspad doesn't change the firewall by itself. Either:

- allow the *Windows Defender Firewall* prompt on the first start for **Private networks** only. That rule is for
  the program, not a port, so it still works if Statspad moves to another port ([Port](#port)), or
- in an **administrator** PowerShell, a rule for the program. The installed app:

  ```
  netsh advfirewall firewall add rule name="Statspad" dir=in action=allow protocol=TCP profile=private remoteip=localsubnet program="$env:LOCALAPPDATA\Statspad\server\statspad.exe"
  ```

  Run it from your own account (`$env:LOCALAPPDATA` must be yours), and again after reinstalling to another
  folder. From source, the program is Python, which other programs use too, so allow Statspad's port range
  instead:

  ```
  netsh advfirewall firewall add rule name="Statspad" dir=in action=allow protocol=TCP localport=8790-8799 profile=private remoteip=localsubnet
  ```

  `remoteip=localsubnet` lets in only devices on your own network; leave it out if screens reach the PC over
  Tailscale. If `statspad status` ever shows a port outside 8790-8799 (all ten were taken), add that port too, or free one of
  them, run `statspad port reset` and restart Statspad ([Port](#port)). (PORT-7: the firewall rule is per program, or
  per range from source.)

Your home Wi-Fi must be set to **Private** (Settings → Network & internet → Wi-Fi → your network). Never allow it
on Public networks, and never forward the port on your router.

### Optional extras

- **GPU stats**: NVIDIA cards need nothing. For other GPUs, run
  [LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor) with its web server on
  ([manual, GPU stats](manual.md#4-gpu-stats)).
- **Statsy**: a local model with [Ollama](https://ollama.com), your own OpenAI or Anthropic API key, or Claude Code
  or the Codex CLI already signed in on the PC. Pick one in setup.
- **Voice**: speech to text uses the local whisper server of OpenWhispr
  on the PC. Spoken replies use a Piper voice if you add one, else Windows' own voices
  ([manual, Assistant](manual.md#7-assistant)).

## macOS

**The app:** download `Statspad-X.Y.Z-aarch64.dmg` (Apple silicon, macOS 14 or newer) from the
[latest release](https://github.com/Bkapk/statspad/releases/latest) (or run `sh install.sh`, which checks its
SHA-256), open it and drag Statspad to Applications. The app is signed with a stable self-signed identity
(not an Apple Developer ID). macOS still warns on first open. The identity stays the same across updates, so keychain
and permission grants should no longer need to be given again after each update. To get past the warning: Control-click Statspad in Applications, choose **Open**, then **Open** again. On recent macOS, if there's no Open
button: try to open it once, then **System Settings → Privacy & Security**, scroll down to the message about
Statspad, **Open Anyway**. Statspad then lives in the menu bar (no Dock icon) with the same menu as on Windows.

**From source:**

```
git clone https://github.com/Bkapk/statspad
cd statspad
uv sync
uv run statspad
```

Without uv:

```
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/statspad
```

On this path, use `.venv/bin/statspad` wherever the docs say `uv run statspad`. Statspad runs in the terminal
you started it from; Ctrl+C stops it.

- **Media** reads Spotify and Music through AppleScript; macOS asks once whether the app running Statspad may
  control them.
- **Remote** needs Accessibility permission for the app running Statspad (System Settings → Privacy & Security →
  Accessibility), then a restart of Statspad. If Remote stops responding after an update, turn Statspad off and on
  again in that list.
- The battery tile shows the Mac's own battery; wireless-device batteries are Windows only.
- Macros, Lock PC and the Windows and Clipboard tiles are Windows only.
- `statspad start` isn't available: use `statspad run`, or `statspad autostart on` for a LaunchAgent.

Details and the permission caveats: [platforms.md](platforms.md#macos-details).

## Linux

The server runs, with System, Weather, Calendar, To-dos, Markets, Clock and Statsy. Media, volume, Remote, macros
and autostart aren't available. Install as on macOS; Statspad runs in the terminal you started it from, and Ctrl+C
stops it.

## Port

Statspad listens on **8790**. If another program already uses 8790, Statspad never fails to start because of it:

- **First start (PORT-1):** 8790 if it's free, else the next free port in 8790-8799, else any free port Windows gives out.
  The port it took is saved in `config.json` (`"port"`).
- **Every later start (PORT-2)** uses the saved port, so a screen's saved home-screen page keeps working (the page and the
  screen's key belong to that exact address and port). If another program holds it, Statspad waits about 4 seconds
  for it, then moves to the next free port, saves it, and says so in its log.
- **Screens follow by themselves (PORT-3)** and stay paired: the PC announces the new port on the network (mDNS), and a
  screen that can't reach the old port tries this PC's address on 8790-8799 and its last known port, then searches
  nearby addresses on those ports. When the PC answers and proves it knows the screen, the page moves to the new
  address and takes its key along. No new pairing.
- **Outside 8790-8799 (all ten taken):** the PC still announces itself on the network, but a screen whose network
  doesn't resolve `.local` names can't guess the port. About 12 seconds after it loses the PC its **connection
  doctor** opens: type the address the PC shows (the tray tooltip or the first setup step, for example
  `192.168.1.20:51234`) and tap *Connect to this address*. The setup page says so in a note under the PC's
  address. To bring Statspad back into the range so screens find it by themselves again, free one of 8790-8799,
  then run `statspad port reset` (it forgets the saved port) and restart Statspad: the tray menu's **Stop server**,
  then **Start server**, or, if you started it with `statspad run`, Ctrl+C and `statspad run` again (on Windows,
  also the stop and start commands in *Windows: the installer* above). It then takes the first free port from 8790. Restarting alone isn't enough: a saved port that is free is always used first.
- **Where to see it (PORT-4):** the tray icon's tooltip and its status line ("Statspad is running at
  192.168.1.20:8791", from the running server), `statspad status` ("Running: yes, on port 8791 (saved port 8790)"
  when the two differ), the setup page, the pairing QR code and link all show the address and port in use.
- **8765 is never used (PORT-5)**, not even as a fallback: another app often uses it on the
  same PC. A saved or chosen 8765 is refused before Statspad sends anything to it.
- **`STATSPAD_PORT` or `--port N` (PORT-6)** pick a port for that start only: exactly that port or an error if it's
  taken (no fallback), and it's never saved over the stored port. Both take 1-65535 except 8765; 0 is refused. To
  move Statspad for good, edit `"port"` in `config.json` and restart it.

## Data folder

Settings, to-dos, the list of paired screens and the log live in one folder per user, never next to the code:

| System | Folder |
|---|---|
| Windows | `%APPDATA%\Statspad` |
| macOS | `~/Library/Application Support/Statspad` |
| Linux | `~/.config/statspad` (or `$XDG_CONFIG_HOME/statspad`) |

`statspad status` prints it. `STATSPAD_DATA` or `--data DIR` picks another one. While the server runs it keeps
`runtime.json` there (the port it really listens on, its PID, device id and version), so `statspad status`, `stop`
and `open` reach the running server even after it moved ports; the server removes the file when it stops, and the
CLI ignores one whose PID isn't running.

## Update

**The installed app:** Statspad checks for updates at start and every 6 hours, downloads and verifies a newer
release in the background, and the tray item then says **Update ready, restart (X.Y.Z)**. It never restarts by
itself. To check now, click the tray icon, then **Check for updates**. While *Updates* is on in setup (the Modules
step, on by default), the setup page and screens show "Update available", and the setup page, the app's Settings or
an admin screen can restart into it with one click. *Check for updates automatically* (the tray menu, Settings and setup;
on by default; with *Updates* off, only the tray menu) turns the automatic check off; the tray app keeps that choice.

An update is downloaded from the GitHub release, and installed only if its signature matches the key built into
Statspad (minisign) and its version is newer; a download larger than 256 MB is dropped. Statspad stops, the installer runs without questions (a small progress
window shows for a few seconds), and Statspad starts again in the tray, without opening the browser; settings, paired
screens and keychain entries stay. Screens reconnect by themselves, usually within 15 seconds of the click.

**From source:** Statspad never checks. In the project folder:

```
git pull
uv sync
```

Then restart it:

- **Windows:** `uv run statspad stop`, then `uv run statspad start` (in the background) or `uv run statspad` (in
  this terminal).
- **macOS and Linux:** stop the running copy with Ctrl+C in its terminal and start it again with
  `uv run statspad`. On a Mac with autostart on, run `uv run statspad autostart off` and then
  `uv run statspad autostart on` so the LaunchAgent starts the new version.

## Uninstall

**Windows, the installed app:** Settings → Apps → Installed apps → Statspad → Uninstall. The uninstaller quits
Statspad, turns Start at sign-in off and takes it off your PATH. Tick **Delete the application data** to also delete
the data folder and Statspad's entries in the Windows Credential Manager (`statspad purge --yes`); leave it unticked
to keep your settings and paired screens for a later install. Remove the firewall rule yourself if you added one
(below).

**Windows, from source:**

```
uv run statspad autostart off
uv run statspad stop
```

Then delete the project folder and the data folder, and the firewall rule if you added one:
`netsh advfirewall firewall delete rule name="Statspad"` (administrator terminal). The calendar link, API keys and
the PC's own keys are entries named "Statspad" in the Windows Credential Manager; remove them there.

**macOS:** if you turned autostart on, run `uv run statspad autostart off` (it unloads the LaunchAgent and removes
`~/Library/LaunchAgents/statspad.plist`). Stop a copy running in a terminal with Ctrl+C. Then delete the project
folder and the data folder (the PC's own pairing keys are in a private file there, so they go with it). API keys
and the calendar link are entries named "Statspad" in the login keychain (Keychain Access); an older version may
have left its pairing keys there under the same name.

**Linux:** stop it with Ctrl+C, then delete the project folder and the data folder. Keys stored in the system
keychain are entries named "Statspad" there.
