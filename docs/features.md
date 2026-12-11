# Features

What Statspad does on Windows and macOS, by area. Features that run on Windows only are marked
*(Windows)*. Each feature is a module: switch one off and it does no work, and its tiles and
pages disappear from your screens. Pages come in light and dark.

## On the screen

### System
- CPU: total, per thread, clock speed and a 60-second graph.
- Memory, network up and down, disks and uptime.
- Updated about once a second.
- *(Windows)* GPU load, temperature and VRAM on NVIDIA cards, through NVIDIA's driver interface. Other GPUs need
  [LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor) running with its web server on.
- Laptop battery.

### Media and sound
- **Now playing:** artwork, title and artist, play/pause and skip. On Windows, for apps that report playback to
  Windows, such as Spotify or a browser tab. On a Mac, for Spotify and Music; the first time, macOS asks whether
  Statspad may control the player. The seek bar works where the app supports seeking.
- **Volume:** set it and mute. *(Windows)* Switch the sound output (speakers, headphones, a headset).

### Macro buttons *(Windows)*
- Hotkeys, app launches, media keys, volume and Lock PC.
- A button sends an ID. The PC looks it up in your own config and runs that action, or refuses it.
- A screen needs the `macros` permission before its buttons work.

### Remote
- Use the tablet as the PC's trackpad: move, click, scroll, and type up to 200 characters at a time.
- Off until you switch it on. Turns itself off after 2 minutes without input by default (1, 2, 5 or 10 minutes),
  and when the tablet that turned it on disconnects.
- It can't press shortcuts, and it can't unlock the PC.
- On a Mac, it needs Accessibility permission (System Settings › Privacy & Security › Accessibility).

### Windows, clipboard and devices *(Windows)*
- **Open windows:** tap one to bring it to the front. Lock the PC.
- **Clipboard:** send text to and from the PC. Off by default; up to 10,000 characters.
- **Batteries:** Logitech mice and keyboards and the DualSense controller.

### Statsy, the assistant
- Ask by typing, hold the talk button and speak into the PC's microphone, or use Conversation mode. Talking through
  the tablet's own microphone comes in a later version.
- Replies can be read aloud: a Piper voice if you downloaded one, Windows' own voices on Windows, or the tablet's
  browser voice.
- Bring your own AI: a local model with Ollama, your own OpenAI or Anthropic API key, or Claude Code or the Codex
  CLI already signed in on the PC. Statspad runs no paid AI service of its own.
- Statsy can press the buttons you allow it, at most 3 per answer, and only for a screen with `macros`. It can add
  to-dos. It has no other tools.
- Speech to text runs on the PC by default, through a Whisper server on `127.0.0.1`. If you set a different
  transcription address in `config.json`, the audio of each voice turn goes to that address.
- **AI usage:** your Claude and Codex plan limits on a page. Codex limits come from the Codex CLI's own files on the
  PC. The Claude check is off until you turn it on in a screen's Settings; then it runs every 15 minutes by default,
  and each check is a tiny call that counts toward your Claude usage. See [privacy.md](privacy.md).

### Weather
- Now, the next 10 hours and 7 days.
- For your location if you allow it in setup (*Use my location*), a city you search for, or New York until you pick
  one.
- Auto theme follows sunrise and sunset when weather is available.

### Calendar and to-dos
- Upcoming events from a private calendar link (Google, iCloud, Outlook).
- A to-do list stored on the PC. Paired screens can tick and add to-dos.

### Markets (optional, coming soon)
- A watchlist of up to 8 stocks or currencies, with day change and charts. Off unless you turn it on.

### Clock
- Analog or digital, warm and dim after sunset, shifting a few pixels each minute against burn-in.

## Home and layout
- Home is a grid of tiles from the modules that are on.
- **Layout editor** in the app on the PC, for each paired screen: drag a tile to move it, or use the arrow keys, 1-6
  to size it and Del to remove it. *Undo* and *Use default* are one click away.
- **Sizes:** 1x1, 2x1, 1x2, 2x2, 3x2, 4x2 and 6x1 (a full-width row). Each tile lists the sizes it supports.
- **Tablets** get a landscape layout (6 columns) and a portrait one (4 columns, scrolls). Portrait follows landscape
  until you customize it.
- **Phones** get one layout: one column upright, two sideways.
- A screen with the `admin` permission can also edit its own Home in Settings › Home on this screen.
- Two editors can't overwrite each other by accident: a save based on an old version is refused.
- Swipe between pages, or tap the dots for a menu of the pages.
- On an iPad or iPhone you can add the dashboard to the Home Screen. The page asks to open full screen from there.

## On the PC or Mac
- **Windows installer:** `Statspad-Setup-X.Y.Z.exe` for Windows 10 or 11, 64-bit. Per user, no admin. The
  uninstaller keeps your data unless you tick *Delete the application data*.
- **Mac:** `Statspad-X.Y.Z-aarch64.dmg` for Apple silicon, macOS 14 or newer.
  How to install: [install.md](install.md).
- **The Statspad app:** a window, and an icon in the Windows tray or the Mac menu bar. Setup runs in the window;
  afterwards it shows this PC's overview, paired devices, pairing, health and settings. Closing the window keeps
  Statspad running in the tray or menu bar.
- **Setup in five steps:** name the PC, pick modules, connect weather, calendar and Statsy, pair a screen, done.
- **Health:** one row per part of Statspad (modules, port, firewall, network name), marked OK, a warning or a
  problem, each with a one-line fix.
- **Start at sign-in:** on by default; on a Mac, through a LaunchAgent. The Windows installer asks first (default
  Yes). Change it on setup's last step (*Start Statspad when I sign in*), in the app's Settings, or in the tray or
  menu bar menu.
- **Updates:** the installed app checks GitHub Releases shortly after it starts and then every 6 hours, and
  downloads a new version in the background. The tray or menu bar then shows *Update ready, restart*; the update installs when
  you choose that, and only with a valid signature. Automatic checks are on by default; turn them off in the tray or
  menu bar menu, or in Settings.
- **The `statspad` command:** status, start, stop, pair, screens, allow, revoke, demo and more. See
  [manual.md](manual.md).
- **Demo:** `statspad demo` shows the dashboard with made-up data. It runs in a temporary folder that's deleted when
  it stops, serves this PC alone (`127.0.0.1`), blocks internet lookups, and its buttons, keys and app launches print
  what they would do in the terminal instead of doing it.
- **Ports:** 8790, or the next free port up to 8799. Paired screens follow a port change on their own.

## Pairing and security
- Pair by scanning a QR code, by opening the pairing link, or by typing a 6-digit code.
- Links and codes work once, for 10 minutes. A code stops working after 10 wrong guesses, and an address that types
  5 wrong codes waits 10 minutes. Up to 64 screens.
- **The first screen**, paired during setup, waits for your *Approve* click on the PC and becomes the owner with
  every permission.
- **Typed codes** need approval too: the tablet and the PC show the same 4-digit check number.
- **Later links** pair at once with view and media, and the PC lists the new screen with **Undo**. Turn on *Ask me
  before a new device joins* to approve those as well (off by default).
- Six permissions per screen: `view`, `media`, `remote`, `macros`, `assistant`, `admin`. Revoke a screen at once.
- Each screen has its own 128-bit key. The PC derives it when needed from its pairing secret and a random value for
  that screen. The pairing secret lives in Windows Credential Manager or the macOS login keychain, or in a
  local fallback file if no keychain works. The screen receives its key while pairing (wrapped, when it pairs by link), and the paired browser saves
  it locally; after that, sign-ins answer a fresh challenge. Storage details:
  [privacy.md](privacy.md#what-stays-on-the-pc).
- The PC answers your local network and Tailscale, and refuses public addresses unless you change that in
  `config.json`.
- Finds the PC again after its address changes: its `.local` name, its last addresses, then a search of the local
  network. If that takes a while, the connection doctor lets you type the address.
- Full model: [security.md](security.md). What reaches the internet: [privacy.md](privacy.md).

## For developers
- **Write a module:** a manifest in one registry, with tests that check it does no work while off.
  [modules.md](modules.md)
- **MCP server:** `statspad mcp` lets AI apps on the same PC read stats and press allowed buttons. Off by default.
  [mcp.md](mcp.md)
- The screen pages (`index.html` and `setup.html`, with `grid.js`) are plain ES5 with no build step; CI checks the
  syntax of every page in `web/`. They're written for Safari back to iOS 9.
- AGPL-3.0-or-later.

## How Statspad compares

Other tools do parts of this, and several do some things better: deeper sensor detail, native apps, plugin
ecosystems, more host systems. The table covers what each product's own pages say, checked on 9 December 2026.
Several have paid tiers; see each vendor's pricing page for current prices.

| Mark | Meaning |
|---|---|
| **✓** | Included in the free version |
| **Paid** | Needs a paid tier |
| **Beta** | The vendor labels it beta |
| **—** | We didn't find it on the linked pages. That doesn't prove it's missing; corrections are welcome in an issue. |

"Screen runs in a browser" means the tablet or phone opens a web page, with no app to install on it.

| | Screen runs in a browser | Live PC stats | Media controls | Macro buttons | Trackpad | Windows host | macOS or Linux host | Free version | Open source |
|---|---|---|---|---|---|---|---|---|---|
| **Statspad** [0] | ✓ | ✓ | ✓ | ✓ (Windows only) | ✓ | ✓ | ✓ (macOS) | ✓ | ✓ |
| **MoBro** [1] | ✓ | ✓ | Paid | Paid | — | ✓ | — | ✓ | — |
| **AIDA64 RemoteSensor** [2] | Paid | Paid | — | — | — | ✓ | — | — | — |
| **Macro Deck** [3] | ✓ | ✓ | ✓ | ✓ | — | ✓ | ✓ | ✓ | ✓ |
| **Stream Deck Mobile** [4] | — | — | — | ✓ | — | ✓ | ✓ | ✓ | — |
| **Touch Portal** [5] | — | — | — | ✓ | — | ✓ | ✓ (Linux: Beta) | ✓ | — |
| **dustyPad** [6] | ✓ | — | ✓ | ✓ | — | — | ✓ | ✓ | — |
| **spacedesk** [7] | Beta | — | — | — | — | ✓ | Beta (macOS) | ✓ | — |
| **Rainmeter** [8] | — | ✓ | — | — | — | ✓ | — | ✓ | ✓ |
| **Unified Remote** [9] | — | — | ✓ | — | ✓ | ✓ | ✓ | ✓ | — |

**Notes and sources**

0. **Statspad:** free, AGPL-3.0-or-later. Windows 10 or 11, 64-bit, and macOS on Apple silicon. Macro buttons are
   Windows only; on a Mac, media controls cover Spotify and Music. The trackpad is off until you switch it on.
   [platforms.md](platforms.md)
1. **MoBro:** Windows 10/11 (64-bit) host, dashboards in a browser on phones, tablets and other displays, with a
   drag-and-drop builder. The free tier has a full dashboard with up to 25 live metrics. Actions (tap to launch an
   app, control media playback or run a task) are in the paid tiers and come from plugins. The desktop host's
   source isn't in the vendor's public repositories. [Product](https://mobro.app/) ·
   [Pricing](https://mobro.app/pricing/) · [Repositories](https://github.com/orgs/ModBros/repositories)
2. **AIDA64 RemoteSensor:** part of AIDA64 Extreme for Windows, a paid licence; it shows a sensor panel in a tablet
   or phone browser. Proprietary.
   [RemoteSensor](https://forums.aida64.com/topic/2636-remotesensor-lcd-for-smartphones-and-tablets/?comment=12336&do=findComment) ·
   [Store](https://www.aida64.com/online-store)
3. **Macro Deck:** free, Apache-2.0, Windows, macOS and Linux host. You use the deck from a phone, a tablet, a
   browser or compatible hardware. Built-in widgets include CPU, RAM and GPU gauges and a CPU history graph; the
   Music Player widget shows and controls what Spotify or Jellyfin is playing. Its docs cover browsers back to iOS 9,
   with reduced effects. An optional native Companion app has a one-time fee. The project says Macro Deck 3 is in
   active development and some parts are incomplete.
   [Guide](https://docs.macro-deck.app/guide/) · [Concepts and widgets](https://docs.macro-deck.app/guide/concepts/) ·
   [Compatibility](https://docs.macro-deck.app/guide/compatibility/) ·
   [Repository](https://github.com/Macro-Deck-App/Macro-Deck)
4. **Elgato Stream Deck Mobile:** native iOS and Android app for Windows and macOS hosts. Six keys in the free
   version; more keys need a paid upgrade, sold as a subscription or a lifetime purchase. The current US App Store listing needs iPadOS 17 or later.
   [Product](https://www.elgato.com/us/en/s/stream-deck-mobile) ·
   [Purchase options](https://help.elgato.com/hc/en-us/articles/19662381509261-Stream-Deck-Mobile-Pro) ·
   [App Store](https://apps.apple.com/us/app/elgato-stream-deck-mobile/id1440014184)
5. **Touch Portal:** native iOS and Android app with buttons for OBS, streaming and automation. Windows and macOS
   hosts; Linux is in open beta (AppImage). Free version, plus a paid one-time upgrade. The App Store listing needs
   iPadOS 13 or later. [Product](https://touch-portal.com/) ·
   [Desktop platforms](https://touch-portal.com/faq.php?faqid=supported-desktop-platforms) ·
   [App Store](https://apps.apple.com/us/app/touch-portal/id1410172542)
6. **dustyPad:** an old iPad's browser as a controller for a Mac (macOS 13+), with media controls, shortcuts and
   widgets. The vendor reports testing on iOS 9. Windows is listed as coming soon. Free, plus a paid one-time
   upgrade. [Product](https://dustypad.com/) · [Pricing and FAQ](https://dustypad.com/#pricing)
7. **spacedesk:** turns a tablet or another computer into an extended or mirrored Windows display. It shows your
   desktop rather than a dashboard of its own, so PC stats would come from a separate monitoring app on that
   display. Viewers for Android, iOS and Windows, plus an HTML5 browser viewer listed as beta on the downloads page.
   Windows host; the macOS host (14.4 or later) is labelled beta. Free for private use; business licences are paid.
   [Downloads](https://www.spacedesk.net/download/) ·
   [System requirements](https://manual.spacedesk.net/SystemRequirements1.html) ·
   [Licensing](https://www.spacedesk.net/licensing/)
8. **Rainmeter:** free, GPL-2.0 desktop widgets for Windows, with CPU, memory and other readings, drawn on the PC's own
   desktop. [Site](https://www.rainmeter.net/) · [Repository](https://github.com/rainmeter/rainmeter) ·
   [Getting started](https://docs.rainmeter.net/manual/getting-started/)
9. **Unified Remote:** native phone and tablet apps that work as a keyboard, trackpad, media remote or presentation
   clicker; Windows, macOS, Linux and Raspberry Pi hosts. Free with 18 remotes; the full version is a paid one-time
   upgrade. The US App Store listing needs iPadOS 18 or later. Proprietary.
   [Features](https://www.unifiedremote.com/features) · [Downloads](https://www.unifiedremote.com/download) ·
   [App Store](https://apps.apple.com/us/app/unified-remote/id825534179)

**Media controls** and **live stats** marked — for Stream Deck Mobile and Touch Portal may come through their
plugins; we compared what the linked pages list.

**When another tool fits better:** MoBro or AIDA64 if you want deep sensor detail and a fully custom panel. Stream
Deck or Touch Portal if you stream and want OBS integrations and a plugin ecosystem. Macro Deck if your PC runs Linux,
you want macro buttons on a Mac, or you want to build your own deck. dustyPad if you want Mac shortcuts on an old
iPad. spacedesk if you want a real
second display. Unified Remote if you mostly want a phone as a remote. Rainmeter if the widgets can live on the PC's
own screen.

Statspad isn't affiliated with the products named here. Stream Deck is a trademark of Elgato (Corsair). Other
product names are trademarks of their owners.
