# Getting started

From nothing to a paired tablet. Statspad runs on a Windows PC; the tablet only needs a browser on the same Wi-Fi.
Install details for each system are in [install.md](install.md).

## 1. Install it

Download `Statspad-Setup-X.Y.Z.exe` from the [latest release](https://github.com/Bkapk/statspad/releases/latest)
and run it. It installs for your user only, without admin. The installer isn't code-signed yet, so Windows may say
"Windows protected your PC": click **More info**, then **Run anyway** ([install.md](install.md#windows-the-installer)
has how to check the file first). It asks whether Statspad should start when you sign in.

When it finishes, the Statspad icon appears in the notification area (by the clock; it may be under the ^ arrow),
the server starts in the background, and the Statspad window opens on the setup page. When Windows asks about the
firewall, allow **Private networks** only, and make sure your Wi-Fi is set to **Private** in Windows.

The installer also puts the `statspad` command on your PATH: open a **new** terminal to use it.

## 2. Try the demo (optional)

```
statspad demo
```

It opens `http://127.0.0.1:8780/` in this PC's browser with made-up data: a demo PC, its stats, music, weather,
to-dos and canned Statsy answers. Nothing reaches the internet, nothing about your PC shows, and the buttons do
nothing. `statspad demo --setup` shows the first-run setup instead, and `statspad demo --app` the PC's own app page
(devices, health, settings) with made-up data. Ctrl+C stops it and deletes its temporary
folder.

**From source instead** ([install.md](install.md#windows-from-source)): in the folder where you cloned Statspad,
`uv sync`, then `uv run statspad`, and use `uv run statspad` wherever this page says `statspad`. The server then
runs in that terminal window, which prints something like:

```
Statspad on port 8790 (12 actions)
Open on the tablet:  http://statspad-mypc.local:8790/  or  http://192.168.1.20:8790/
First run: set Statspad up at http://127.0.0.1:8790/setup on this PC, or open the address above on the tablet.
Setup code for the tablet: 482913 (valid 10 min; this PC's setup page shows it and can make a new one)
```

Keep that window open: it is the server. The installed app shows the same address and code on its setup page and
in `statspad status`.

If another program already uses port 8790, Statspad takes the next free port (8791, 8792 ... up to 8799), keeps it
from then on, and shows that port in the addresses above, in `statspad status`, on the setup page and in the QR code
([install.md](install.md#port)).

## 3. Set it up

On the first run Statspad opens the setup page in its window (tray icon menu → **Open setup** opens it in the
browser again). When you finish on the PC, **Open Statspad** takes you to the app page (this PC's overview, devices,
pairing, health and settings); **Open in browser instead** opens that page in your browser. Do
the setup there, or on the tablet: open the address it shows and type the setup code. Setting up on the tablet also pairs that tablet as your own
screen with every permission.

Setup has five steps:

| Step | What you choose |
|---|---|
| Welcome | The PC's name. This step also shows the address and code for doing the setup on the tablet instead |
| Modules | Which features run. Each one is a tile on Home; a module that is off has no tile and does no work at all. Markets is off unless you turn it on |
| Connect | The weather place (this PC's location if you allow it, a city search, or New York), a calendar link, and Statsy's AI |
| Pair | Pair a screen: scan the QR code or open the address on the tablet and type the 6-digit code, then approve it here |
| Done | A summary where you can change any choice, and starting with Windows (only if you turn it on) |

![The Pair step of setup, in the demo](screenshots/setup-4-pair-dark-ipad-landscape.png)

The calendar link and API keys go to the Windows Credential Manager, never to a file, and setup never shows them
again. More on pairing and on what each permission allows: [pairing.md](pairing.md).

## 4. Use it

Open the address on the tablet. If your browser supports it, add Statspad to the Home Screen (Safari: Share → Add
to Home Screen) so it opens full screen, and pair from there. Swipe between pages, or tap the dots at the bottom for
a menu of every page.

On Android, use Chrome 158 or newer and scan the QR code: it opens the Statspad app page. Tap **Install**,
open Statspad from its icon and tap **Allow** when Chrome asks about your local network; it pairs by itself. The code
waits up to 5 minutes while you install, and it lasts 10 minutes at most: scan a new one if it ran out.

## 5. Run it in the background

The installed app already does: the tray icon's menu stops and starts the server, turns **Start at sign-in** on or
off, and quits. The same from a terminal:

```
statspad status         # running or not, the address to open, autostart, the log file
statspad stop           # stop the server (the tray icon stays)
statspad start          # start it again
statspad autostart on   # start Statspad at sign-in
```

From source, stop the window (Ctrl+C) and use `uv run statspad start` to run it hidden, and
`uv run statspad autostart on` for a Task Scheduler task called "Statspad" that starts it at sign-in.

## If something doesn't work

- The tablet can't open the page: check the firewall rule and that the Wi-Fi is Private, then try the IP address
  instead of the `.local` name. More in [pairing.md](pairing.md#troubleshooting).
- The tablet lost the PC after a restart: it looks for it by itself and, if that fails, shows the connection
  doctor ([pairing.md](pairing.md#the-connection-doctor)).
- Anything else: [faq.md](faq.md), then the [manual](manual.md).
