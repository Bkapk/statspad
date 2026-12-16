# Statspad manual

Everything Statspad does, in detail: the pages, the `statspad` command, pairing, the network rules, your buttons,
the data sources, Statsy, voice, Remote and every setting. For a first install start with
[Getting started](getting-started.md); the other guides are listed in the [README](../README.md#documentation).

Statspad is one small Python server on the PC and one HTML page in the tablet's browser, over plain http and
WebSocket on one port. The page is ES5 JavaScript with no frameworks, written with older Safari in mind.

The screenshots come from `statspad demo` (made-up data), at iPad landscape size. Every page also comes at iPad
portrait and laptop size, and every setup step, in [screenshots/](screenshots/).

| | Dark | Light |
|---|---|---|
| Home | ![Home, dark](screenshots/home-dark-ipad-landscape.png) | ![Home, light](screenshots/home-light-ipad-landscape.png) |
| System | ![System, dark](screenshots/system-dark-ipad-landscape.png) | ![System, light](screenshots/system-light-ipad-landscape.png) |
| Now Playing | ![Now Playing, dark](screenshots/media-dark-ipad-landscape.png) | ![Now Playing, light](screenshots/media-light-ipad-landscape.png) |
| Assistant | ![Assistant, dark](screenshots/assistant-dark-ipad-landscape.png) | ![Assistant, light](screenshots/assistant-light-ipad-landscape.png) |
| AI Usage | ![AI Usage, dark](screenshots/usage-dark-ipad-landscape.png) | ![AI Usage, light](screenshots/usage-light-ipad-landscape.png) |
| Weather | ![Weather, dark](screenshots/weather-dark-ipad-landscape.png) | ![Weather, light](screenshots/weather-light-ipad-landscape.png) |
| Markets | ![Markets, dark](screenshots/markets-dark-ipad-landscape.png) | ![Markets, light](screenshots/markets-light-ipad-landscape.png) |
| Today | ![Today, dark](screenshots/today-dark-ipad-landscape.png) | ![Today, light](screenshots/today-light-ipad-landscape.png) |
| Clock | ![Clock, dark](screenshots/clock-dark-ipad-landscape.png) | ![Clock, light](screenshots/clock-light-ipad-landscape.png) |
| Remote | ![Remote, dark](screenshots/remote-dark-ipad-landscape.png) | ![Remote, light](screenshots/remote-light-ipad-landscape.png) |
| Settings | ![Settings, dark](screenshots/settings-dark-ipad-landscape.png) | ![Settings, light](screenshots/settings-light-ipad-landscape.png) |

**Pages.** Swipe left/right like the iOS home screen. Tap the dots or the grid button top right for a menu of
every page. Order and which pages show are set in **Settings** (always last; it can't be hidden).

1. **Home**: tiles you arrange yourself: now playing, volume and sound output, weather, hold to talk, to-dos,
   markets, open windows, lock and more (see *Home and the PC tiles*).
2. **System**: full PC stats and your buttons from `config.json`.
3. **Now Playing**: whatever Windows' media session shows (Spotify, a browser tab, any player): artwork, title,
   artist, play/pause, previous/next, a seek bar you can drag, and the volume buttons from your allowlist.
4. **Assistant**: chat with Claude, typed or spoken through the PC's mic (section 7).
5. **AI Usage**: Claude and Codex plan limits as bars: current session and weekly (all models, plus per-model rows when the source has them), each with % used and reset time, and *Last updated* with a refresh button (once a minute) (section 6).
6. **Weather**: now, next 10 hours and 7 days, feels-like, wind, humidity, UV, sunrise and sunset.
7. **Markets**: the watchlist; tap a row for a big chart with 1D / 5D / 1M / 6M / 1Y and day, range and 52-week stats.
8. **Today**: calendar (tap an event for its details) and today's to-do list.
9. **Clock**: analog or a big digital face (long-press to switch). Warm and dim after sunset, and it shifts a few
   pixels every minute against burn-in. Tap anywhere to leave.
10. **Settings**: see *Settings page* below.

**Dynamic Island.** The black pill top centre shows Claude's 5-hour and weekly use on every page (Codex too, if
on). Tap it to open it with bars and reset times; tap again (or *Open AI Usage*) to go to the AI Usage page; tap
outside to close.

**Theme.** Automatic: light from sunrise to sunset at your location (from the weather data; 07:00–19:00 until the
first weather reading). Settings → Theme picks Auto, Light or Dark.

- **Stats, pushed about once a second:** CPU (total, per thread, clock, 60 s graph), memory, GPU (NVML on NVIDIA, else LibreHardwareMonitor),
  network up/down (60 s graph), fixed disks (capacity + read/write rate), uptime.
- **Buttons:** hotkeys, launch apps, media keys and volume. The iPad only sends an action **id**; the server looks it
  up in the allowlist in `config.json`. Nothing the iPad sends is ever run as a command.
- **Pairing:** each screen is paired once with a 6-digit code that you approve on the PC, and gets its own key and
  permissions (see *Pairing* below). There is no shared password.
- **Reconnects by itself** when the PC restarts or the iPad wakes (1, 2, 3… up to 5 s between tries), and finds the PC
  again when its address changes.
- **Connection details:** tap the green *Connected* pill. Latency now and average (a ping every 5 s, every 2 s while
  the sheet is open), server address, how long connected, last update, reconnects, how long the Statspad server and the
  PC have been running, messages and data received, and whether the iPad clock matches the PC. *Reconnect* drops
  and reopens the connection.
- **Greeting:** Home's title says *Good morning / afternoon / evening, NAME* with the date under it. Set the name in
  Settings → Greeting (empty = no name).
- Page is ES5 only, no frameworks, canvas graphs.

## 1. Start the server (PC)

Needs Python 3.11+ on Windows. In the project folder, either with [uv](https://docs.astral.sh/uv/):

    uv sync
    uv run statspad

or with plain pip:

    py -3 -m venv .venv
    .venv\Scripts\python -m pip install -e .
    .venv\Scripts\statspad

`statspad` (or `python -m statspad`) runs the server in that window. The first run copies the example config to
`config.json` in the data folder (below). It then prints:

    Statspad on port 8790 (12 actions)
    Open on the tablet:  http://statspad-mypc.local:8790/  or  http://192.168.1.20:8790/
    First run: set Statspad up at http://127.0.0.1:8790/setup on this PC, or open the address above on the tablet.
    Setup code for the tablet: 482913 (it also shows on this PC's setup page)

Keep that window open. Close it (or Ctrl+C) to stop. For everyday use, run it in the background instead
(see *Background and autostart* below).

### First run: setup

On the first run `statspad` opens the **setup page** (`/setup`) in the PC's browser (`--no-browser` or
`STATSPAD_NO_BROWSER=1` keeps it closed). You can do the whole setup there, or on the tablet: open the address on
the tablet and type the **setup code**. The code works once and for 10 minutes, and 10 wrong guesses throw it away.
A new one appears only when you ask on the PC (open its setup page, tap *New code* there, or run `statspad setup`).
The code pairs that tablet as the owner's screen with every permission. Setup asks for the PC's name, the modules you want (Markets is off unless you turn it on), the
weather location (this PC's location if you allow it, a city search, or New York), a calendar link, Statsy's AI
(a local Ollama model, your own OpenAI or Anthropic key, or an installed Claude Code or Codex CLI), example
buttons, more screens to pair, and autostart.

- The calendar link and API keys go to the Windows Credential Manager, never to a file in the data folder, and the
  setup page never shows them again (only "set" or "not set"). If no keychain works on the PC they can't be saved,
  and the setup page says why.
- On the tablet, setup works only with the code (before setup is done) or, later, from a paired screen with the
  `admin` permission (Settings → Setup). A setup session lasts 30 minutes, only for the device that signed in.
- On the PC itself the setup page needs nothing until setup is done. After that, run `statspad setup`: it opens the
  page through a one-time link (2 minutes, works once), so another user or program on the PC can't change it.
- An install that already has paired screens skips the setup page; `statspad setup` opens it whenever you like.

**Data folder.** `config.json`, `pairing.json` (paired screens, never their keys), `settings.json`, `todo.json`, `logs\`, `voices\` and `.assistant\` live in
`%APPDATA%\Statspad`, not next to the code. `statspad status` prints the path. Env `STATSPAD_DATA` picks another
folder, `STATSPAD_CONFIG` another config file; the options `--data`, `--config` and `--port` do the same for one
command (`statspad --data D:\statspad start`). `statspad autostart on` keeps the folder, and an overridden config
file and port, in the task.

### Background and autostart

Statspad normally runs **hidden in the background** and starts by itself when you sign in to Windows:

| Command | Does |
|---|---|
| `statspad start` | Starts it hidden. If it's already running it only shows the status, so there's never a second copy. |
| `statspad stop` | Stops it. |
| `statspad status` | Running or not, the PIDs, the **tablet URL**, autostart on/off, the data folder, the log file, and the Health rows (the server, discovery and the firewall rule, then one per module; each ok, WARN, FAIL or off, with its fix). |
| `statspad page app` | Opens the app page (this PC's own page) in the browser, signed in. Also `page setup` and `page pair`. The PC never opens the screens' dashboard: it asks for a pairing code, which this PC never needs (`page dashboard` opens the app page). |
| `statspad autostart on` | Starts it at sign-in. |
| `statspad autostart off` | Stops starting it at sign-in (a running copy keeps running until `statspad stop`). |

**The installed app** (`Statspad-Setup-X.Y.Z.exe`) is a tray app that runs the server for you, with a window: the
app page (Overview, Devices, Pair, Health, Settings, About). A left click on the icon, the Start menu entry or the
desktop shortcut opens the window; closing it hides it. The icon's menu (right click): *Open Statspad*,
*Open setup*, *Show pairing QR*, *Stop server* / *Start server*, *Start at sign-in*, *Check for
updates*, *Quit Statspad*. The commands above ask the tray app: `start` and `stop` start and stop its server,
`autostart` is the same switch as *Start at sign-in* (an entry under `HKCU\...\CurrentVersion\Run` that starts the
tray app hidden). The tray app starts the server again if it exits (after 2 s, doubling up to 60 s), and *Quit
Statspad* stops both. Starting Statspad a second time shows the window and adds no second copy.

**The app page** (`/app`) is for this PC only; screens and other computers get 403. The window signs in with a token
the server gives the tray app on each start. In a browser on this PC it opens from setup's *Open in browser
instead* or `statspad page app` (a one-time link, then a sign-in for that tab only, which ends after 30 minutes
without use and after 8 hours in any case). It never asks for a pairing code: that's
for screens. `statspad demo --app` shows it with made-up data.

**From source** (`uv run statspad ...`) there is no tray app:

- `autostart on` makes a Task Scheduler task **"Statspad"** that starts it 15 s after you sign in; `off` removes
  it.
- It runs in **your session**, as you, not as a Windows service: services run in session 0, where the Remote
  pointer, Lock PC, audio devices, the mic and the clipboard can't reach your desktop.
- The task runs `pythonw.exe -m statspad supervise` (no window): a small supervisor that holds a
  one-per-user lock, starts the server with no console, and starts it again if it exits (after 2 s, doubling up to
  60 s). Task settings: no time limit, runs and keeps running on battery, normal priority, a second start is
  ignored.
- Output goes to `logs\statspad.log` in the data folder (`%APPDATA%\Statspad\logs\statspad.log`; 1 MB, 3 older
  files kept). Statspad doesn't write keys, pairing codes or request URLs there, but it does write the first 60
  characters of each voice transcript, so the log can repeat what was said.
- `statspad run` still runs the server in a window for debugging. Run `statspad stop` first, since only one can use
  the port.

### Pairing

Every screen (iPad, phone, browser) is paired once. With Statspad running, on the PC:

    statspad pair

(or **Pair a new device** in the app). It shows a QR code, a short address and a 6-digit code.

- **Scan the QR code** with the screen's camera. It opens a one-time pairing link and the screen pairs by itself.
  The secret part of the link sits after `#`, so the browser never sends it over the network: the screen proves it
  has it with a signature (HMAC-SHA256 of a fresh random value), and the PC sends the new key back encrypted with
  it. The link works once, for 10 minutes, and only while a pairing view on the PC is open (setup, the app and
  the terminal all show the same one; a view that was killed rather than closed leaves it and the code working for
  up to 300 seconds). A screen that pairs
  this way gets `view` and `media` only, and the PC shows a notice with its name, IP address and time, with
  **Undo** (removes it and disconnects it at once) and **OK**. The terminal prints the same, with the
  `statspad revoke ID` command to undo it.
- **No camera:** open the short address on the screen, type the code and a name, tap *Pair*. The screen and the PC
  both show a 4-digit **check number**; the PC shows `"Kitchen iPad" (192.168.1.40) wants to pair.` and asks
  `Allow it (view, media)? [y/N]`. Answer *y* only if the screen in your hand shows the same check number.

The link also waits for your approval, with the same check number, when *Ask me before a new device joins* is on
(next to the QR code; off by default), for the very first screen, and for a link made from a screen. Each screen
gets its own random key (128 bits) and connects by itself from then on.

- A code and its link work **once** and for **10 minutes**; using either one ends both, and so do *New link* and
  closing the last pairing view. *Undo* removes the screen that paired; the PC then shows a new link and code. A wrong
  link doesn't use up the real one. Wrong codes are rate limited: 5 per address and 30 in total per
  10 minutes, then a lockout that doubles each time (up to an hour, a minute for the total limit, so a stranger
  can't lock you out for long); after 10 wrong guesses the code is thrown away. Wrong sign-ins: 10 per address per
  minute.
- The key crosses the network **once**, when the PC hands it to the newly paired screen. After that the screen
  never sends it: at each sign-in the PC sends a fresh random challenge and the screen answers with a signature
  made with its key (HMAC-SHA256). A recorded answer is useless for the next sign-in. The key never goes in a URL
  query or a log.
- The PC doesn't store screen keys at all: it derives each one from a secret of its own and a random salt per screen
  (`pairing.json` holds only the salt). API keys and the calendar link are always in the OS keychain. The PC's own
  keys (that secret and the admin key) are in the keychain on Windows and Linux (`"keyring": false` in config, or no
  working keychain, keeps them in `.secrets.json` in the data folder instead, readable only by you; an old
  `.secrets.json` moves into the keychain at start and is deleted). On a Mac they are always in that private file,
  so macOS doesn't ask for your password after each update.
- To move a screen to a new browser without pairing again you can open `http://PC:8790/#k=KEY&i=ID`: the page
  saves both and removes them from the address bar at once.

**Permissions.** Each screen has its own, checked on the PC for every message and every HTTP request:

| Permission | Allows |
|---|---|
| `view` | Everything you can see, plus ticking and adding to-dos (always on) |
| `media` | Play/pause/skip, volume, mute, sound output |
| `remote` | The Remote trackpad, bringing a window to the front, the clipboard (sent and received) |
| `macros` | Your buttons from `config.json` (hotkeys, apps, Lock PC), also when the assistant asks for one |
| `assistant` | Asking the assistant and seeing its chat, the PC's microphone (hold to talk, conversation mode), spoken replies, refreshing usage limits |
| `admin` | Changing Settings and the Home layout from that screen |

New screens get `view` and `media`; `statspad pair view media assistant` (any list) pairs with more. Anything not allowed
is refused with a *This screen isn't allowed to do that* note.

| Command | Does |
|---|---|
| `statspad pair [PERMS]` | Pair a new screen (see above) |
| `statspad setup` | Open the setup page on this PC (one-time link) |
| `statspad screens` | The paired screens: id, name, permissions, online or last seen and from where |
| `statspad rename ID NAME` | Rename one |
| `statspad allow ID PERMS` | Set its permissions (the list must include `view`) |
| `statspad revoke ID` | Remove it. If it's connected it's dropped at once and shows *This screen was removed on the PC* |

Upgrading from an older version: the old shared token (`.token`, `"token"` in config, `?token=` links) is **not
accepted any more**. Each screen shows *Pair this screen* once; pair it as above. `statspad screens` and the server
window say when an old token is still lying around (it is ignored; delete it whenever you like).

### Finding the PC (name, address changes, doctor)

The server announces itself on the LAN as `statspad-PCNAME.local` (mDNS / Bonjour, service `_statspad._tcp`), so
`http://statspad-mypc.local:8790/` keeps working when the PC's IP changes. `"mdns_name"` in config picks another
name, `"mdns": false` turns the announcement off. It stops when the server stops.

When the screen loses the PC it retries the last address; after 3 failed tries it works down a ladder: the last
address, the `.local` name, the PC's other known IPs, then the 150 addresses nearest the last one in the same /24,
a 22 s pause, then the rest of the /24. It asks each with `GET /hello` and a fresh random number; the PC answers
with a signature over that number and the address it was reached at, made with a key only this PC and this screen
know, and signs only for its own addresses. The screen moves only to an IP address that proved itself this way, so
neither another Statspad nor a device relaying to your PC can pull the screen (and its key) over. A `.local` name only
supplies candidate IPs. About 12 s after the PC was lost (`DOCTOR_AFTER`), while that search still runs, it shows the
**connection doctor**: a box to type an address (checked the same way), what it tried so far, what failed, and
*Search again*. The search goes on behind it; once it has run out the doctor's heading turns to *PC not found*.

### Home network only

Statspad answers only addresses on your own network (private ranges, link-local, and 100.64.0.0/10 for Tailscale);
anything else gets *403*. It also refuses requests whose `Host` isn't this PC (an IP, `localhost`, the PC's name or
`.local` name, or names you add in `"hosts": [...]`), and WebSocket or state-changing requests from another site's
page (`Origin` check). `/hello` tells another site's page nothing but "statspad" and the version.

Traffic is **plain http** on your LAN: sign-ins are protected by the challenge above, but what the dashboard shows
(stats, to-dos, now playing, chat) and the buttons pressed travel unencrypted. Use it only on a Wi-Fi you trust,
such as your home network with WPA2 or better (WPA3 if your router has it), **not** on guest, office, school, hotel
or café Wi-Fi, where other people on the network could watch or tamper with that traffic. **Never forward the port
on your router.**
`"allow_public": true` lifts the address check for setups like a VPN that uses public addresses; the server then
prints a warning on every start.

## 2. Windows Firewall (one time)

The iPad can't reach the PC until Statspad is allowed in. **Not done automatically.** Pick one:

- On first start Windows shows a *Windows Defender Firewall* prompt for Statspad (or Python, from source): tick
  **Private networks** only, click Allow. The rule it makes is for the program, so it covers whatever port Statspad
  uses, also after a move ([Port](#port)).
- Or, in an **admin** PowerShell, for the installed app (a rule for the program, any port):

      netsh advfirewall firewall add rule name="Statspad" dir=in action=allow protocol=TCP profile=private remoteip=localsubnet program="$env:LOCALAPPDATA\Statspad\server\statspad.exe"

  From source, allow Statspad's port range instead (a rule for Python would let in every Python program):

      netsh advfirewall firewall add rule name="Statspad" dir=in action=allow protocol=TCP localport=8790-8799 profile=private remoteip=localsubnet

Your home Wi-Fi must be set to **Private** in Windows (Settings → Network & internet → Wi-Fi → your network).
To remove the rule later: `netsh advfirewall firewall delete rule name="Statspad"`.

### Port

Statspad uses port **8790**, or, if another program has it on the first start, the next free one in 8790-8799
(then any free port). The port is saved in `config.json` and kept on later starts, because a screen's Home Screen
app and its key belong to that address and port. If another program holds the saved port, Statspad waits a few
seconds, then moves to the next free port, saves it and logs `port N is still in use by another program; moved to
port M`. Paired screens find it by themselves (mDNS, then the PC's address on 8790-8799 and the last known port,
then a search of nearby addresses) and stay paired. If all of 8790-8799 were taken, the port is outside the range
screens search: the PC's address on that port then has to be typed once in the screen's **connection doctor**
(the setup page shows a note saying so). The tray tooltip and status line ("Statspad is running at
192.168.1.20:8791"), `statspad status` ("on port 8791 (saved port 8790)" when they differ), the setup page and the
pairing QR always show the address and port really in use. Port **8765 is never used** (another app on this PC commonly uses it), not
even when saved or forced. `STATSPAD_PORT` or `--port` force a port (1-65535, not 0) for one start: no fallback,
not saved.

## 3. iPad: open it and Add to Home Screen

1. iPad and PC on the same Wi-Fi/LAN.
2. In Safari, open the address the server printed (for example `http://statspad-mypc.local:8790/`).
3. Tap **Share** (square with arrow) → **Add to Home Screen** → **Add**, then open **Statspad** from the Home Screen:
   it runs full screen with no Safari bars. Pair from there, since a Home Screen app can keep its own storage,
   separate from Safari.
4. On the PC open **Pair a new device** (or run `statspad pair`) and scan its QR code with the iPad, or type the
   6-digit code and a name on the iPad, tap **Pair**, and answer *y* on the PC (see *Pairing*). Hold the iPad in landscape.
5. Recommended: Settings → Display & Brightness → **Auto-Lock: Never** while it's on your desk, and keep it charging.

A sleeping PC shows "Offline · retrying" and the page reconnects on its own; if the PC got a new address it finds
it (see *Finding the PC*). A screen removed on the PC shows the pairing sheet again.

Tip: a fixed IP for the PC (DHCP reservation in your router) still makes reconnecting fastest.

## 4. GPU stats

**NVIDIA cards need nothing:** the server reads load, temperature and VRAM straight from the driver through NVML
(`nvidia-ml-py`, installed with Statspad). The GPU card shows where the numbers came from (`47°C · NVML`).
`"nvml": false` in `config.json` skips it.

**Other GPUs (optional): LibreHardwareMonitor.** Used when NVML isn't available; the card then says `LHM`:

1. Download LibreHardwareMonitor from its GitHub releases page and unzip it.
2. Run `LibreHardwareMonitor.exe` **as administrator** (needed for most sensors).
3. **Options → Remote Web Server → Run** (default port 8085). Optionally *Options → Run on Windows startup*,
   *Start minimized* and *Minimize to tray*.
4. Check http://127.0.0.1:8085/data.json opens in a browser on the PC.

The deck shows GPU load, temperature and VRAM of the first GPU. With neither source the GPU card shows **—** and the rest
keeps working (the server retries LHM every 10 s). Change or disable with `"lhm_url"` in `config.json` (`""` = off).
Sensor names vary by GPU vendor and LHM version: tested against the NVIDIA layout (`GPU Core`, `GPU Memory Used/Total`).
If your GPU shows "—" with LHM running, open data.json and check the names in `parse_gpu()` in `server.py`.

## 5. Your buttons

Edit `actions` in `config.json`, then restart the server. Each entry:

| Field | Meaning |
|---|---|
| `id` | Unique, 1–40 chars `A-Z a-z 0-9 _ . -`. The only thing the iPad sends. |
| `label` | Text on the tile. |
| `group` | Section heading (tiles are grouped in the order groups first appear). |
| `icon` | Optional: `play next prev vol_up vol_down mute app terminal folder browser keyboard lock screenshot activity mic bolt`. Without it the tile shows the label's first letter. |
| `type` | `hotkey`, `launch`, `media` or `volume` (below). |

    {"id": "taskmgr", "label": "Task Manager", "group": "Shortcuts", "icon": "activity", "type": "hotkey", "keys": "ctrl+shift+esc"}
    {"id": "spotify", "label": "Spotify", "group": "Apps", "icon": "app", "type": "launch",
     "path": "C:\\Users\\you\\AppData\\Roaming\\Spotify\\Spotify.exe", "args": []}
    {"id": "play_pause", "label": "Play / Pause", "group": "Media", "icon": "play", "type": "media", "key": "play_pause"}
    {"id": "vol_up", "label": "Volume Up", "group": "Media", "icon": "vol_up", "type": "volume", "key": "up"}

- `hotkey` keys: `ctrl shift alt win`, `a-z`, `0-9`, `f1-f24`, `esc enter tab space backspace delete home end pageup pagedown left up right down printscreen`, joined with `+`.
- `launch`: `path` + fixed `args` (+ optional `cwd`), started without a shell. Arguments are fixed in config, never sent by the iPad.
- `media` key: `play_pause next prev stop`. `volume` key: `up down mute`.

A bad entry stops the server at start with the reason, so a typo can't silently become a dead button.
Three tiles per row fit best; about 12–15 tiles fit without scrolling (more scroll).

## 6. Weather, markets, calendar, usage limits, to-do

All sources are free and need no account or key.

- **Weather**: [Open-Meteo](https://open-meteo.com), every 10 min. Pick the place in Settings → Weather (city
  search via Open-Meteo's free geocoder) or in config: `"location": {"name": "New York", "lat": 40.7128,
  "lon": -74.006}` (the default; `null` = off). Sunrise/sunset drive the theme.
- **Markets**: Yahoo Finance's public chart endpoint, polled every 60 s while any market is open and every 10 min
  otherwise; the PC caches it, the iPad never calls out. Add, remove and reorder symbols in Settings → Markets
  (up to 8), or edit `"markets"`:
  `[{"symbol": "NVDA", "label": "NVIDIA"}, ..., {"symbol": "EUR=X", "label": "USD/EUR"}]`. Any Yahoo symbol works
  (`EUR=X` is how many euros one dollar buys). If Yahoo fails, currency pairs fall back to the ECB daily rate
  (frankfurter.dev). Shows price, ▲▼ day change in % and a day sparkline with the previous close as a faint line.
  Tapping a row loads its chart for the chosen range (the PC fetches and caches it for 2 min; only symbols in
  your list can be asked for). Yahoo's endpoint is unofficial and can change; then the row shows "—".
- **Calendar**: from a private iCal link, every 10 min. Until you add one the card says
  *Add your calendar link in config.json*. Google Calendar: on a computer open calendar.google.com → ⚙ Settings →
  click your calendar on the left → **Integrate calendar** → copy **Secret address in iCal format**. Paste it as
  `"calendar_url": "https://calendar.google.com/calendar/ical/.../basic.ics"` and restart. iCloud and Outlook ICS
  links work too (`webcal://` is fine). The Today page lists the next 7, 14 or 30 days (Settings → Calendar),
  recurring events included. When nothing falls in that range it says *Nothing in the next N days* and shows the
  next event; *Up next* on Home and the Clock looks up to 60 days ahead either way. Treat the link like a
  password: anyone with it can read your calendar (`config.json` and its backups are in `.gitignore`).
- **Usage limits** (5-hour window and week):
  - **Claude**: read from Claude Code itself. In print mode Claude Code reports the subscription's window usage;
    the server runs a one-word Haiku call every 15 min (Settings → AI usage → Check every, 5–60 min) and also
    reads it after every assistant reply. The refresh button on the AI Usage page asks at once (at most once a minute; the server refuses sooner). Each probe uses a tiny bit of your Claude plan. `"claude": false` turns it off.
  - **Codex**: read from the Codex CLI's own log files (`%USERPROFILE%\.codex\sessions`), the last rate-limit
    reading it wrote. It only changes when you use Codex; once that reading's reset time has passed it shows 0 %
    and "Reset". Nothing is signed into or scraped. `"codex": false` turns it off.
  - If a number can't be read the card shows "—" with the reason.
- **To-do**: add, tick, reorder (Edit → ↑ ↓, ✕ deletes). Saved on the PC in `todo.json`. At midnight finished
  items go away and unfinished ones stay, marked *From yesterday*. Up to 40 items.

## 7. Assistant

Statsy answers through the AI picked in setup (`statspad setup`, *Statsy*):

- **Ollama**: a local model on this PC (`http://127.0.0.1:11434`, found by itself; setup lists its models). No
  account, nothing leaves the PC. Ollama speaks plain HTTP, so the prompt goes unencrypted over loopback: any program
  on this PC could read it, nothing on the network can. Statspad only ever talks to Ollama at that loopback address.
- **OpenAI** or **Anthropic**: your own API key, pasted in setup and kept only in the PC's keychain. It is sent only
  in the auth header to the provider's own HTTPS address, never to a screen or a log. Setup can name a model;
  without one Statsy uses a small, fast default (`"assistant": {"models": {"openai": "...", "anthropic": "..."}}` in
  `config.json` overrides it). You pay the provider for what Statsy asks.
- **An installed CLI**: Claude Code or Codex, already signed in on this PC (below). No API key.

Every provider gets the same snapshot, history, button allowlist and `[[run:]]` / `[[todo:]]` rules, and none of them
gets tools. The snapshot's to-dos are only the ones the owner screen or Statsy added; items from other screens or an
AI client (MCP) stay out of it. A provider without its key or model says so on the Assistant page and nothing is sent. The deck shows
which AI answers.

The CLI engines, switched on the Assistant page or in Settings → Assistant → *Engine*:

- **Claude**: the **Claude Code CLI already signed in on this PC** (your Claude subscription). If `claude` isn't
  on PATH, install Claude Code and run `claude` once to sign in, or set `"assistant": {"claude_path": "..."}`.
- **ChatGPT**: the **Codex CLI signed in with your ChatGPT plan** (`codex exec`, the copy the Codex app installs in
  `%LOCALAPPDATA%\Programs\OpenAI\Codex\bin`, else `codex` on PATH, or `"assistant": {"codex_path": "..."}`).
  Models: *Sol* (`gpt-6.2-sol`, default) or *Terra* (`gpt-6.1-terra`); effort Low / Med / High. Any other model is
  refused (GPT-6-Astra is blocked on purpose). Measured here: about 3–4 s for a short spoken answer, Claude Sonnet
  about 2.5–3 s.

Speech to text is **not** done by the chat model: OpenWhispr's local whisper turns your voice into text on the PC,
and only that text goes to Claude or ChatGPT. There is no free ChatGPT transcription route without an API key, and
whisper is already local and fast, so it stays, whichever AI answers. No paid speech service is involved.

**AI apps on this PC (MCP).** Claude Desktop, Claude Code, Cursor and other MCP clients can read stats, now
playing and to-dos, add to-dos and press your macros through `statspad mcp`. It is off by default and has its own
key; see [mcp.md](mcp.md).

    "assistant": {"enabled": true, "model": "sonnet", "timeout": 90,
                  "actions": ["prev", "play_pause", "next", "vol_down", "vol_up", "mute", "notepad", "explorer", "taskmgr", "lock"]}

**Model and effort.** Opus or Sonnet, each with its own effort (Low, Med, High, X-High, Max), switched on the
Assistant page or in Settings. They map to `claude --model opus|sonnet --effort low|medium|high|xhigh|max`
(checked against Claude Code 2.1.333; an unknown effort is never passed on).

### What it knows

Every question carries a fresh snapshot from the server: date and time, your name, CPU / RAM / GPU and uptime, what's
playing, volume and output, weather now, today and tomorrow (and the next days), markets, Claude and Codex usage
with when each limit resets, today's to-dos, the next calendar events, open windows (only when the Windows tile or
page is on) and device batteries. Text from outside (song titles, window names, events) can't contain `[[`, so it
can't smuggle in an action. The last 8 turns go along; answers that will be spoken are asked for in short, plain
spoken sentences (no lists or markdown).

### Voice (push to talk)

Older tablet browsers can't use a microphone, so **the PC records**. Hold the orb on the Assistant page and speak; let go
to send. The orb grows with your voice (the PC streams its mic level ~12×/s), then the text appears as your
message and the answer streams in. With *Speak replies* on, the answer is spoken; the text is always shown. Tap the
orb while it speaks to stop it.

### Talking back (text to speech)

The **PC makes the speech** with a free local voice and the iPad plays it:

1. **Piper** (`piper-tts`), if you've put a Piper voice in the data folder's `voices\` (optional, a manual
   download of about 60 MB, for example `en_US-lessac-medium.onnx` from the Piper voices; about 70 ms per sentence
   after warm-up).
2. Otherwise **Windows' own voices** (Microsoft Mark / Zira / David, through WinRT).
3. Neither: the iPad's own `speechSynthesis` voice.

*Settings → Assistant → Replies play on*: **iPad** (default; a short WAV the iPad fetches from `/tts` with the deck
token, kept in memory only, last 4) or **PC speakers**. *Settings → Voice → Test spoken replies* plays a sample.
`"tts": {"enabled": false}` in config.json turns the PC voice off; `"tts": {"voice": "..."}` picks another Piper
voice file in `voices/`.

**How the tablet plays it.** Safari on iPad plays sound only after a tap, so the page plays the PC's audio through
one `<audio>` element that it unlocks with a 0.1 s silent clip inside your first tap; later replies then play on
their own. If a clip doesn't start within 4 s, the page falls back to the browser's `speechSynthesis`.

### Voice mode (no chat, just the orb)

Open it with **Voice mode** on the Assistant page or a quick **tap** on the Home talk tile (holding the tile still
talks as before). Full screen, one calm orb in your accent colour, dark or light with the theme. Two modes, picked at
the top (remembered on the iPad):

- **Hold to talk**: hold the orb, speak, let go.
- **Conversation**: tap the orb once. The PC mic keeps listening; when you stop speaking (~0.8 s of quiet) it
  transcribes, answers aloud, then listens again. The mic is muted while the reply plays so it doesn't hear itself.
  Tap the orb to interrupt a reply (or cancel while it's thinking), **Stop** to end. It ends on its own after
  *Settings → Voice → Conversation ends after* (1, 2, 5 or 10 min, default 2) without speech, or when the iPad
  disconnects. Conversation replies are always spoken, even with *Speak replies* off.

Listening detection is a small level-based detector on the PC (`voice.Segmenter`): it learns the room's noise floor in
the first half second (a steady fan doesn't count as speech), needs 120 ms of sound to start, keeps 300 ms before the
first word, drops coughs and clicks under 0.3 s, and cuts a turn at 20 s. *Captions in voice mode* (off by default)
shows what it heard and the reply under the orb. The same allowlisted actions work by voice, with the same limits.

**When the mic fails, the orb turns orange and says why** (for about 20 s, also on the Hold to Talk tile):

| Orb says | Meaning | Fix |
|---|---|---|
| No microphone | Windows has no active input, or the one picked in Settings is unplugged | Plug it in, or pick another in Settings → Voice |
| Mic blocked by Windows | The Windows privacy setting blocks desktop apps | PC: Settings › Privacy & security › Microphone › *Let desktop apps access your microphone* |
| Mic is silent | The recording was digital silence (loudest sample under 16 of 32768): muted, gain at zero or the wrong input | Pick another mic in Settings → Voice, or turn the gain up |
| Transcriber is off | OpenWhispr's whisper server didn't answer | Start OpenWhispr on the PC |

Settings → Voice lists the PC's microphones (re-read with *Refresh microphones*); the pick is saved on the PC and
checked against a fresh list, so only a real, connected microphone can be chosen. The Windows default is used when
none is picked.

Speech to text runs **on the PC, locally**, with whisper.cpp:

1. **OpenWhispr** (if it's running): its whisper.cpp server on `127.0.0.1:8178`, with the model and GPU setting
   you chose in OpenWhispr. Measured here: 0.32–0.43 s from letting go to text on the client for a 3.6 s phrase
   (CUDA, `ggml-small`).
2. **Fallback**: if OpenWhispr isn't running, the deck starts OpenWhispr's own `whisper-server` program with the
   same model on `127.0.0.1:8179` and stops it when the deck stops (0.5 s for the first clip here, then ~0.1 s).
3. Neither installed: the orb is grey and says why. Install OpenWhispr (free, local) and download a model in it.

Audio stays in memory (max 30 s, never written to disk) and nothing leaves the PC. Clips under 0.35 s are
ignored. Uses the mic picked in Settings → Voice, else `"voice": {"device": "USB"}` from config (a name part
or index), else the Windows default input. Other keys: `"enabled"`, `"whisper_url"`, `"fallback_port"`. Spoken requests go through exactly the same
safety limits as typed ones.

Replies stream in; the last 8 turns go along as context and 24 are kept, in memory only
(*Clear conversation* wipes them).

**Safety limits:**
- ChatGPT (Codex) runs with `--ignore-user-config` (no MCP servers, plugins or hooks from `~/.codex`),
  `--ignore-rules`, `-s read-only`, `approval_policy="never"`, web search off, `--ephemeral`, in a folder of its own, with
  the shell, code mode, apps, plugins, browser, computer use, image tools, multi-agent and memories disabled, so any
  tool call fails closed. `OPENAI_API_KEY` / `CODEX_API_KEY` are removed so it can't bill an API key. It gets the same
  marker rules as Claude.
- Claude runs headless with **no tools at all**: `--tools ""` (no shell, no file access, no web),
  `--strict-mcp-config` (no MCP servers), `--setting-sources ""` (none of your hooks, plugins or permissions),
  `--disable-slash-commands`, `--no-session-persistence`, its own system prompt, in an empty `.assistant` folder.
  `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` are removed so it can't bill an API key.
- It can only *ask* for something by writing `[[run:ID]]` or `[[todo:text]]`. The **server** checks each id against
  `assistant.actions`, which must be a subset of your button ids (the server refuses to start otherwise), and runs
  at most 3 per reply. Anything else is refused and shown as a ✕ chip. It can't delete files, send messages or
  emails, buy anything or run commands, because none of that exists to ask for.
- Leave buttons out of `assistant.actions` if you don't want it pressing them (Terminal and Screenshot are out by
  default).
- Only paired screens with the `assistant` permission can ask, and a button the assistant asks for runs only if
  the screen that asked also has `macros`.
- Each question uses your Claude or ChatGPT plan like any Claude Code / Codex prompt. `"enabled": false` turns the page into a notice.

## Home and the PC tiles

Home is a grid of tiles. A tile takes a **cell** of columns × rows: 1x1, 2x1, 1x2, 2x2, 3x2, 4x2 or 6x1 (the
cells each tile allows are in the table below). Landscape has 6 columns, portrait 4; a phone shows one column (two
when it is turned sideways) and every tile is full width. Tiles fill from the top left in order; when they need more
than the screen's rows, Home scrolls. A bigger cell shows more, not just bigger: more rows in a list, a line of the
last minute's CPU or network, the time in the track, sunrise and sunset, and so on. Nothing is made up to fill space:
a line the screen has no history for yet is simply not drawn.

**Each screen has its own Home.** Every screen starts on the default layout and keeps following it until it gets one
of its own. Two places edit it, and both save through the PC:

- **On the PC:** Statspad › **Home layout** lists every paired screen with a live preview at that screen's real size
  and shape (it packs the tiles with the same code the screen uses, `web/grid.js`). Pick a cell for each tile, turn
  tiles on and off, change the order, and save; an online screen re-lays out at once, an offline one on its next
  connect. Portrait follows landscape until you *Customize portrait*. *Use default* puts a screen back on the
  default; *Default for new screens* edits the default itself.
- **On the screen:** **Settings → Home** (needs the `admin` permission) edits this screen's layout only (the
  orientation it shows now, when it has its own portrait): a size for each tile, ↑ ↓, on/off, and *Reset Home
  layout*.

If two editors save at the same time, the later save from an older copy is refused and the editor reloads the
current layout, so neither overwrites the other unseen. The PC keeps the layouts in `settings.json` and accepts only
known tile ids, each at most once, in a cell that tile allows.

Older Safari has no CSS Grid, so the page packs and positions the tiles itself (`web/grid.js`, plain ES5 for iOS 9).

| Tile | Cells | What it does |
|---|---|---|
| Now Playing | 2x1, 2x2, 3x2, 4x2, 6x1 | Artwork, title, ◀◀ ▶ ▶▶. 2x2 and up add artist · album and the time in the track; drag the time bar to seek (when the player allows it). 3x2/4x2 put the words and transport beside a large cover; 4x2 also says where it plays. Tap anywhere else for the Now Playing page. The app label takes its colour from the artwork (kept readable: at least 4.5:1 contrast), else the accent |
| System | 1x1, 2x1, 2x2, 3x2, 6x1 | CPU, memory, GPU. 2x1 and up add a line of the last minute's CPU; 2x2 adds download/upload with their line; 3x2 adds a bar per core (and disks when there's room); 6x1 is one row with download and upload. Tap for the System page |
| Volume | 1x1, 2x1, 1x2 | Drag to set the PC's volume; mute button. 2x1 names the output (tap it to switch); 1x2 is a vertical fader |
| Output | 1x1, 2x1, 1x2 | The current sound output (2x1 adds its level). 1x2 lists the outputs: tap one to make it the default. Tap for a sheet with volume and every output |
| Weather | 1x1, 2x1, 1x2, 2x2, 4x2, 6x1 | Now, high/low. Bigger cells add the next hours (columns or rows), feels-like, wind and humidity, the week with sunrise and sunset (4x2). Tap for the Weather page |
| Hold to Talk | 1x1, 2x1, 1x2 | Hold, speak, let go: the answer opens in a sheet and is spoken (needs the assistant and voice). 2x1 and 1x2 show the last answer (1x2 also the question) |
| Lock PC | 1x1 | Runs the `lock` action from `config.json` (shows *Not in config* if there's none). Both `"type": "lock"` and the old `win+l` hotkey call Windows' LockWorkStation (Windows ignores a Win+L keypress sent by a program) |
| Markets | 2x1, 1x2, 2x2 | Watchlist with ▲▼ day change in %, as many symbols as fit; 1x2 and 2x2 add the day's line per symbol |
| Today | 2x1, 1x2, 2x2 | To-dos with tick boxes and the done ring, then *Up next* from the calendar: fewer to-dos leave room for more events, and roomy rows add where. A layout saved with Today at 4x2 (before 0.1) loads at 2x2 |
| Windows | 2x1, 2x2 | Open windows with app icons; tap one to bring it to the front. 2x2 lists more, with the app's name when there's room |
| Clipboard | 2x1, 2x2 | The PC's clipboard text and when it was copied; *Send* puts text from the iPad on the PC's clipboard. Off until Settings → Features → Clipboard is on |
| Battery | 1x1, 2x1 | Battery of wireless devices: Logitech HID++ mice and keyboards (MX Master 4 through Bolt/Unifying or Bluetooth) and the DualSense. %, a bar or iOS-style battery, green with ⚡ while charging, red at 20 % and below. Devices that are off or out of range are hidden. Read every 30 s, read-only (`hidapi`); `"battery": false` turns it off. 1x1 with one device shows a large %; 2x1 adds names and state, and *+N more* when they don't fit |
| Uptime | 1x1, 2x1 | How long the PC has been on; 2x1 adds since when and the last 7 days (the example module, `docs/modules.md`) |

**Allowlists for PC control.** The iPad never names a device or window by itself:

- Sound outputs: `audio_out` must carry an id from the server's **fresh** list of active playback devices
  (re-read at that moment); anything else is refused. Volume is a number 0–100, mute is true/false.
- Windows: `focus` must carry a handle from a **fresh** list of visible, titled top-level windows; anything else
  is refused. `/winicon` serves an icon only for a handle on that list.
- Clipboard: text only, up to 10,000 characters, no NUL, and only while the Clipboard switch is on. Reading is pushed
  only when the text changes.

WebSocket messages (signed-in screens only; permission in brackets): `volume {value}`, `mute {on}`,
`audio_out {id}` (media), `audio`, `windows` (view), `focus {id}`, `clipboard {text}` (remote). The server pushes
`audio`, `windows` and `clipboard` states and answers with `result {action, ok, error}`. HTTP:
`GET /winicon?t=TICKET&id=..` (PNG; the ticket is a per-connection value the server hands out at sign-in, not the key). The PC-screen peek was removed in v2.5.
Needs `pycaw` and `comtypes` (installed with Statspad on Windows). `"pc": false` in config turns all of this off.

## Remote (the iPad as the PC's trackpad)

The Remote page turns the iPad into a trackpad: one finger moves the pointer (faster swipes go further), a tap is a
left click, a two-finger tap a right click, two fingers dragged scroll. Below: *Left click*, *Right click* and a
text box that types its text on the PC.

**It is off until you turn on the switch at the top**, and then an orange *Remote on* badge shows in the header on
every page. The PC turns it off again:
- after 2 minutes without input (Settings → Remote: 1, 2, 5 or 10 min),
- when the iPad that turned it on disconnects,
- and it can't turn on at all with `"remote": false` in `config.json`.

What the PC accepts (checked on the PC, only from screens with the `remote` permission, only while on): relative moves up to 600 px, left/right
clicks, wheel up to 1200, and up to 200 characters of plain text typed as Unicode characters (no Enter, Tab, Esc,
Ctrl or Win, so it can't press shortcuts). Rate limits per second: moves 70, clicks 8, scrolls 30, texts 3; more is
dropped with a *Slow down* note. Windows doesn't accept input from a program on the lock screen, so the Remote
can't unlock the PC.

**Smooth pointer (v2.7).** The page sends the raw finger movement with its duration about every 16 ms. The PC
applies the speed curve (Settings → Remote → *Pointer speed* Slow/0.8×/Normal/1.3×/Fast, *Pointer acceleration*
on/off; velocity smoothed over a few messages) and a high-priority thread plays each message back in ~3 ms steps
over the finger's own time, 24 ms behind the finger so Wi-Fi jitter doesn't stall it, catching up when it falls
more than 70 ms behind. Fractions of a pixel carry over instead of being rounded away. Windows' own pointer speed
and *Enhance pointer precision* still apply on top; if the pointer feels too fast or uneven, try the presets
first, then that Windows setting.

**Unlocking with the PIN from the iPad is not built, on purpose.** The sign-in screen runs on Windows' secure desktop,
which ignores input from programs; getting past it would need a credential provider or a SYSTEM service that stores
or passes on your PIN, which weakens sign-in. Unlock at the PC (or with Windows Hello).

## Performance (older iPads)

Settings → Performance: **Low power** (default) or **Performance**. Low power drops blurred shadows and animated
bars and updates the Home tiles every 3 s instead of every second. In both modes the page skips work while Safari is
in the background and only rewrites numbers that changed.

Measured in Edge with the CPU slowed 6× over 15 s (before → after v2.5, low power):

| Page | Script | Style | Style recalcs | Total task time |
|---|---|---|---|---|
| Home | 118 → 90 ms | 14 → 6 ms | 17 → 6 | 1040 → 890 ms |
| System | 163 → 90 ms | 699 → 9 ms | 1525 → 16 | 2901 → 1025 ms |
| AI Usage | 111 → 81 ms | 13 → 4 ms | 18 → 4 | 968 → 872 ms |

On an older iPad also: run it from the Home Screen icon (not a Safari tab), close other Safari tabs, turn on
Settings → General → Accessibility → *Reduce Motion* and *Increase Contrast → Reduce Transparency*, turn
Background App Refresh off, keep a few GB free, and restart the iPad now and then.

## 8. Clock and night

Settings → Clock: analog or digital, seconds on/off, warm colours at night, and *Show the clock when idle at
night* (after 5–60 minutes without a touch, only between sunset and sunrise; Off by default).

## Settings page

Everything on it is saved **on the PC** in `settings.json` (next to `todo.json`), so every iPad or browser sees the
same setup and it survives restarts. The server checks every change (known keys and values only, e.g. one of 8
accent colours, 5–240 min probe interval, valid coordinates, up to 8 well-formed symbols) and refuses anything
else. Only a screen with the `admin` permission can change them. **Pairing, permissions and the allowed buttons
can't be changed from the iPad**; they live only on the PC.

- Greeting: your name for Home's title
- Appearance: theme Auto/Light/Dark, accent colour, spacing Compact/Spacious
- Pages: on/off and order
- Home: this screen's tiles on/off, order and cell; Features: Clipboard (off by default)
- Voice: which PC microphone records; test spoken replies
- Remote: pointer speed, pointer acceleration, turn off after 1/2/5/10 min without input
- Calendar: show 7, 14 or 30 days on the Today page
- Performance: Low power / Performance
- Assistant: model, Opus and Sonnet effort, speak replies (Statspad 0.1 is English only: speech in and out)
- AI usage: Claude on/off and how often, Codex on/off, Codex in the island
- Weather location (city search), market symbols, clock options
- *Reset to config.json* deletes `settings.json`'s values and goes back to the defaults from `config.json`.

## Config file

`config.json` (in the data folder; the defaults are in `statspad/config.example.json`): `port` (default 8790; written by Statspad when it had to take another one, see [Port](#port); env `STATSPAD_PORT` or `--port` override it for one start, not saved), `old_ports` (written by Statspad: earlier ports, so screens left there may still ask it), `lhm_url`, `host` (bind address, default `0.0.0.0`),
`mdns` / `mdns_name`, `hosts`, `allow_public`, `keyring` (see *Pairing* and *Home network only*),
`actions`, `location`, `markets`, `calendar_url`, `usage`, `assistant`, `voice`, `clock`, `pages`, `media` (`false`
= no Now Playing), `nvml`, `battery` and `remote` (each `false` = off). `location`, `markets`, `pages`, `clock`, the assistant model and the usage switches are only the
starting values; once changed in Settings, `settings.json` wins. Env `STATSPAD_CONFIG` points to another config file,
`STATSPAD_DATA` to another data folder. The older `DECK_*` names of these variables still work.

Note: on Windows a server on `0.0.0.0:PORT` does not fail if another app already holds `127.0.0.1:PORT`. If the page
on the iPad works but `http://127.0.0.1:PORT` on the PC shows something else, pick another port.

## Checks

    .venv\Scripts\python -m unittest discover -s tests -t .   # logic, HTTP/WS, settings, voice, media, PC tiles, CLI; never presses keys
    node tools\check_es5.js                                 # page JS parses as strict ES5 (older Safari)
    node tools\test_connect.js                              # the page's address/ring/#k= helpers (also run by the tests)
    .venv\Scripts\python tools\live_check.py http://127.0.0.1:8790   # against the running server, on the same PC

`live_check.py` pairs a temporary screen through the PC-only API (loopback and your admin key), checks the page,
`/hello`, refused codes and keys, the Origin check, sign-in, ~1/s stats cadence and permissions, then revokes that
screen. It fires an action only if you add its id as a second argument. `tools/shot.js` (Node, playwright-core, Edge)
renders every page, the open island, the menu, the sound output sheet and Settings → Home in both themes, checks that every Home tile fits the screen, and checks swipe, island and menu taps (start the server with `STATSPAD_FAKE_PC=1` so it uses stand-in devices, windows and clipboard):
`set STATSPAD_SCREEN_KEY=<key of a paired test screen>` and `set STATSPAD_SCREEN_ID=<its id>`, then `node tools\shot.js "http://127.0.0.1:8790/?x=1" screenshots`. Tests use `STATSPAD_VOICE_FAKE_WAV` (a recorded
clip instead of the mic); never point a test server with that clip at a working assistant, since it asks for real.

## Not done automatically (on purpose)

No firewall rule, scheduled task or startup entry is created until you ask for one. To start Statspad with
Windows, run `statspad autostart on`.

## Files

`statspad/`: `server.py` server · `cli.py` the `statspad` command (run, background, autostart, pairing) ·
`pairing.py` codes, keys, permissions, secrets · `access.py` sign-in, permission table, LAN/Host/Origin checks,
pairing routes · `discovery.py` mDNS announcement · `paths.py` data
folder, config and env names · `platform/` OS adapter (Windows today) · `feeds.py` weather, markets, calendar, usage ·
`media.py` Windows media session · `assistant.py` Claude Code / Codex bridge · `voice.py` push-to-talk, conversation
listening + whisper · `providers.py` Statsy's Ollama, OpenAI and Anthropic adapters · `mcp.py` the MCP server for AI
apps on this PC (`docs/mcp.md`) · `tts.py` spoken replies · `settings.py` validated settings · `todo.py` to-do store · `pc.py`
volume, outputs, windows, clipboard, screen · `battery.py` device batteries · `remote.py` trackpad ·
`config.example.json` defaults.
`web/index.html` the tablet page · `tests/` unit tests (`test_server.py`, `test_v3.py` … `test_v7.py`,
`test_cli.py`, `test_pairing.py`, `test_connect.py`) · `tools/` ES5, connect helpers, live and screenshot checks · `pyproject.toml` package and dependencies ·
`uv.lock` pinned versions for `uv sync`.
