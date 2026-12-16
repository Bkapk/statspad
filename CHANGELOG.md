# Changelog

All notable changes to Statspad are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.10.1] - 2026-12-16

### Fixed

- Android: scanning the QR code goes straight to the app page and never uses the one-time link up in the browser tab,
  also when the tab already had a pairing. *Use this browser instead* is on the install page.
- Android: an installed app that was already running picks up a new QR scan, keeps the link until the PC has answered,
  waits for you to tap *Allow*, and doesn't create a second screen for a PC it already belongs to.
- The pairing link now waits up to 5 minutes (was 30 seconds) while the PC's pairing page is hidden, so installing the app
  doesn't cancel it. The error for a used or expired link says what to do.
- Android: when the app page can't be reached (no internet), the QR page says so and offers to pair in the browser.
- Android: a link to a different PC asks before the app switches to it; the app keeps its PC until the new pairing works.
- The app always loads its files from one version: the service worker goes to the network first and uses its copy when
  the network fails or takes longer than 4 seconds.

## [0.10.0] - 2026-12-12

### Added

- Android: Statspad installs as a real app in Chrome 158 or newer. Scan the PC's QR code, tap *Get the app*, then
  *Install*, open it from its icon and tap *Allow*: it pairs by itself and runs full screen. The app's page comes from
  go.statspad.app; the PC's data still goes only between the PC and the screen. iPad, iPhone and other browsers work
  as before.

### Changed

- New colours: cooler dark greys with fine edges, clearer accents, and easier to read grey text in light mode.
- New logo: the three meters are staggered into an S. App, tray and home screen icons now use a light tile.
- The logo stands out in both themes: a light tile in dark mode, a dark tile in light mode (README, the app window,
  setup and the browser tab).

### Fixed

- Mac: the menu bar icon is black or white like the other icons there, not in colour.

## [0.9.2] - 2026-12-11

### Changed

- Mac: macOS may ask for Accessibility, Automation, the microphone and your keychain permission once more, because
  this is the first build with Statspad's stable self-signed identity. That identity is meant to let macOS keep
  those grants from one update to the next.
  It is not an Apple Developer ID: macOS still warns on the first open of a downloaded copy.

### Fixed

- Pairing, settings and config files are written more reliably, so a crash or power loss mid-save no longer
  leaves a broken file.
- Mac: no orphan server is left running after the tray app crashes.
- The `statspad` command proves it holds the admin key before it changes anything.
- Statsy's to-do suggestions are no longer trusted blindly: they follow the same checks as every other action.
- The web page reconnects more reliably after a network drop or a PC restart.
- Only one Statspad runs at a time: `statspad run` says it is already running and stops; the tray app stops an
  older copy it finds left running and starts its own.
- Mac: macOS no longer asks for your login password again and again for Statspad's own keys. They now live in a
  private file in the data folder; your screens stay paired.
- Start at sign-in on a Mac refuses to turn on while Statspad runs from a disk image, and says to move it to
  Applications first.

## [0.9.1] - 2026-12-09

### Added

- Macros on a Mac: the buttons run there too (keys, media, volume, text, links, apps), with a window switcher, the
  clipboard, and an Accessibility guide on the screen and in Settings that says what to allow and opens the right
  page. A macro that needs a Windows key says "not for this OS" on a Mac instead of guessing.
- Claude and Codex usage on a Mac.
- Android: the dashboard fills the whole screen, with a home-screen shortcut and sharper, opaque icons.

### Changed

- Update messages are calm. No release yet or a GitHub outage now reads "No update available right now", and no
  network reads "Couldn't reach GitHub, will try again later", in the tray, in Settings and in setup, never as an
  error. A bad signature, a wrong version or an address that isn't https is still a real error, also when the
  update was downloaded automatically.
- A new config lets Statsy run only the media, volume and Lock buttons; buttons that open apps, open links, type
  text or press shortcuts stay off for Statsy until you tick them (existing configs keep their own choice).
- An older "any OS" button with Windows-key shortcuts counts as a Windows button, so a Mac never shows or runs it.
- A macro run stops after 10 seconds in all, counting the time each step itself takes.
- Statspad needs Python 3.11 when run from source (the app already ships it).

### Fixed

- Pairing an iPad or iPhone carries over to the page the Home Screen shortcut opens, so it no longer asks to pair
  again.
- HTTPS certificates on a Mac: weather, markets, calendar feeds and the AI providers verify with a bundled
  certificate list (the packaged app has none of its own).
- Port detection on a Mac: a port that only times out on loopback counts as taken, so Statspad moves on to the next.
- Saving a button in the macro editor leaves every older entry in `config.json` exactly as it was, including its
  line endings.
- Updating a Mac from 0.9.0 keeps its media, volume and Lock buttons, and Statspad starts even when Statsy's list
  names a Windows-only button (it is skipped on the Mac).

### Security

- Pillow 13, which fixes the open critical and high advisories in the older version.

## [0.9.0] - 2026-12-08

The first release.

### Added

- A dashboard page for a tablet on your home network: live PC stats, macro buttons, now playing, volume and sound
  output, weather, markets, calendar, to-dos, open windows, clipboard, a Remote trackpad, a clock for the night,
  and Statsy, the assistant. Dark and light themes.
- A taken port never stops Statspad: port 8790, else the next free one in 8790-8799, else any free port; the port is
  saved and kept, and paired screens follow a move without pairing again. Port 8765 is never used, and nothing is
  ever sent to it. The tray tooltip, `statspad status` and setup show the address and port really in use; outside
  8790-8799, setup says to type that address once in a screen's connection doctor, and `statspad port reset`
  brings it back into the range at the next start.
- One `statspad` command: run, start and stop in the background, status, autostart at sign-in, pairing and screen management, setup, and `statspad demo`.
- First-run setup in the Statspad app window on the PC (or on the tablet with a one-time code). Start at sign-in is
  on by default; turn it off in the installer, on setup's last step or in Settings.
- Pairing per screen with its own key and permissions, and revoke: scan a QR code (a one-time link for 10 minutes;
  a screen paired this way gets view and media only, with Undo on the PC), or type a 6-digit code and approve on
  the PC with a 4-digit check number. The first screen is always approved on the PC.
- Home layout editor in the Statspad app: per screen, drag tiles and pick sizes from 1x1 to a full-width row, with
  Undo and Use default. Tablets keep separate landscape and portrait layouts; phones get one.
- Finding the PC again after its address changes: its own `.local` name, the last addresses and a search of the
  local network, then a connection doctor.
- Modules: every feature can be turned off, and a module that is off does no work at all.
- Statsy answers through Ollama on the PC, OpenAI or Anthropic with your own key, or an installed Claude Code or
  Codex CLI. Speech to text runs on the PC.
- An optional MCP server (`statspad mcp`) for AI apps on the same PC, off by default.
- A demo mode with fake data, for trying Statspad and for screenshots.
- Windows 10 or 11 and macOS 14 or newer (Apple silicon); Linux runs the server without the OS controls.
- A Windows installer (`Statspad-Setup-X.Y.Z.exe`, per user, no admin) with a tray app: open the dashboard or setup,
  show the pairing QR code, stop and start the server, Start at sign-in, check for updates, quit. It adds the
  `statspad` command to the PATH; its uninstaller keeps your data or, if you tick it, deletes it.
- A macOS app (`Statspad-X.Y.Z-aarch64.dmg`) for Apple silicon, macOS 14 or newer: a menu bar icon with the same
  menu, start at sign-in, the Mac's own battery, media and volume through AppleScript, Remote with Accessibility.
- Updates, on by default: Statspad checks GitHub at start and every 6 hours, downloads and verifies a newer release
  in the background, and the tray says "Update ready, restart". It never restarts on its own, and asks GitHub once
  more right before it installs, so a release pulled in the meantime never installs. Turn the check off with the
  tray's "Check for updates automatically" tick, or the same switch in Settings and setup. The check is a plain download of latest.json: nothing about this
  PC is sent.
- The Claude usage page reads your plan limits through Claude Code only after you turn it on (off by default; each
  check counts toward your Claude usage).
- `install.ps1` and `install.sh`: download the installer and check it against the release's `SHA256SUMS`, or
  install from source with uv.

### Security

- LAN-only server with `Host` and `Origin` checks, challenge-response sign-in, per-screen permissions checked on
  every message, rate limits on codes and keys.
- API keys and the calendar link are kept in the OS keychain only.
- Updates install only if their minisign signature verifies against the key built into the app and names the
  version it signs. Releases are signed in a separate CI job that builds nothing; the build job never sees the
  key. The installer isn't code-signed yet: Windows SmartScreen warns on first open (docs/install.md).

[Unreleased]: https://github.com/Bkapk/statspad/compare/v0.10.0...HEAD
[0.10.0]: https://github.com/Bkapk/statspad/compare/v0.9.2...v0.10.0
[0.9.2]: https://github.com/Bkapk/statspad/compare/v0.9.1...v0.9.2
[0.9.1]: https://github.com/Bkapk/statspad/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/Bkapk/statspad/releases/tag/v0.9.0
