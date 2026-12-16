# Security model

What Statspad protects, how, and what it doesn't. To report a vulnerability, see [SECURITY.md](../SECURITY.md).

## What it is

A server on your PC that a tablet on your home network connects to. The tablet can see the PC's stats and, with
the right permissions, control media, press the buttons you configured, move the pointer and ask Statsy. So the
questions are: who can connect, what each screen may do, and what can reach the PC's input.

## Who can connect

- **Your network only.** The server answers private addresses, link-local addresses and Tailscale
  (`100.64.0.0/10`); anything else gets 403. `"allow_public": true` in `config.json` lifts this for setups like a
  VPN with public addresses, and the server then warns on every start. Never forward the port on your router.
- **Only this PC's names.** Requests whose `Host` isn't an IP address, `localhost`, this PC's name or `.local`
  name, or a name you add in `"hosts"` are refused, which blocks DNS rebinding (it needs a DNS name; who may connect
  at all is the address check above). WebSocket and state-changing requests from
  another site's page are refused by an `Origin` check.
- **Screens left on another port.** When Statspad has to move to another port ([install.md](install.md#port)), a
  paired page still open at the old address asks the PC at the new one. For that, `/hello` (the PC's name, id,
  addresses and port, and its proof that it knows the screen) may be read by a page on a private or `.local`
  address at port 8790-8799 or one of the last 4 ports Statspad used (`old_ports` in `config.json`). Pages on any
  other origin, a public address or port 8765 read only "statspad" and the version, as before. The page trusts the
  new address only after that proof, and then moves its key there in the URL fragment (`#k=`), which never reaches
  a server or a log. Everything past `/hello` still needs the screen's own sign-in.
- **The Android app's page.** Chrome installs only HTTPS pages, so the app is the same dashboard page served from
  `https://go.statspad.app`. The server accepts that one origin, spelled exactly, and only for what a screen needs:
  `/hello`, pairing (`/pair`, `/pair/link`, `/pair/wait`), `/ws`, and the ticketed pictures and sounds. Setup, the app
  page and the PC-only commands refuse it. It has to pair and sign in like any other screen. The page talks only to
  private addresses (10.x, 172.16-31.x, 192.168.x), runs only its own script (a Content-Security-Policy with a hash)
  and refuses to run in a frame. **What you trust:** whoever controls go.statspad.app could change that page and act as
  any screen paired through the app, within that screen's permissions. A screen that pairs in the browser doesn't
  depend on it. The traffic to the PC is plain http on your network, as for every screen.
- **Only paired screens.** Stats, data and controls need a paired screen's sign-in. Without one, a browser on your
  network gets the page itself, pairing, setup (with its code, see below) and `/hello`, which names the PC so a
  screen can find it again.
- **The CLI proves the server first.** `/hello` gives the PC's id to anyone, so before `statspad pair`, `screens` and
  the other PC-only commands send the admin key, the server must sign a fresh nonce (with the host and port) using
  that key. A program that took over the port can't, and gets no key.
- **The app page** (`/app`, the PC's own window) is for this PC only: a request must come from loopback with a
  loopback `Host`, and still needs a sign-in; being on loopback is never enough. Each server start makes a random
  256-bit owner token, kept in memory and sent only to the tray app over the tray link. The window opens
  `/app#owner=<token>` (a fragment, so no request or log carries it); the page trades it once at
  `POST /app/api/session` (constant-time compare, the CSRF header) for a session bound to that address, and
  takes it out of the address bar. A browser on this PC gets in only through a one-time `/app/open` link from setup's
  Finish on this PC or `statspad page app` (the admin key); any use spends it. Screens keep exactly their access.
- **This PC's sessions are never cookies.** Browsers send a cookie for `127.0.0.1` to every port there, and another
  Windows account on the PC can listen on one of them. So the one-time links (`/app/open`, `/setup/open`) land on
  `#s=<session token>`, the page moves it to `sessionStorage` (per origin, port included, and per tab), takes it out
  of the address bar, and sends it in the `X-Statspad-Session` header; a session counts only from that header, from
  loopback, from the address it was given to. A session ends after 30 minutes without a request, and after 8 hours
  (the app page) or 30 minutes (the setup page) in any case; the window signs in again by itself with its owner
  token. Screens' setup sessions are cookies bound to the screen's own address, as before.
- **The app page has a strict Content-Security-Policy**: its one inline script and style by SHA-256 hash, requests
  to its own origin only, no frames, forms, plugins or other sources. The setup page has none: Safari on iOS 9, which
  must run it, doesn't support hash sources.
- **The demo** (`statspad demo`) listens on `127.0.0.1` only, with made-up data. Any browser or program on this PC
  gets a demo screen with every permission and no pairing, and none of its buttons, keys or launches reach the PC:
  they only print.

## Pairing and keys

- A screen is paired with a 6-digit code that works once, for 10 minutes, and that you approve on the PC after
  comparing a 4-digit check number on both screens. Wrong codes are rate limited per address and in total, with a
  lockout that doubles each time; after 10 wrong guesses the code is thrown away.
- Or it scans the QR code, a one-time link with a 128-bit token after `#` (the browser never sends that part).
  The screen proves it has the token with an HMAC-SHA256 of a fresh nonce, and the PC sends the new key back
  encrypted with the token. The token works once, for 10 minutes, and only while a pairing view on the PC is open
  (it ends when the last one closes, or 300 seconds after a killed view stopped asking); it is marked used before the screen is added, a wrong token doesn't burn it, and the PC refuses link
  pairings from itself. Such a screen gets `view` and `media` only and shows on the PC with its IP address, time and
  an *Undo* button until you dismiss it. The first screen, links made from a screen, and every pairing while *Ask
  me before a new device joins* is on wait for your approval with a check number.
- Each screen gets its own random 128-bit key. The key crosses the network **once**, when the PC hands it to the new
  screen. After that the screen never sends it: each sign-in answers a fresh random challenge with an HMAC-SHA256
  signature. A recorded answer is useless for the next sign-in. The key never goes in a URL query or a log.
- **The PC doesn't store screen keys.** It derives each one from a secret of its own and a random salt per screen;
  `pairing.json` holds only the salt. That secret and the PC's admin key live in the OS keychain (Windows Credential
  Manager, macOS Keychain); without a working keychain, or with `"keyring": false`, they go to `.secrets.json` in
  the data folder, readable only by you. On a Mac they, and the AI client's key, are always in that file (0600, in a
  0700 folder): the keychain would ask for your login password again after every update. The paired browser keeps
  its own key in its local storage.
- **What you type in** (the calendar link, OpenAI and Anthropic keys) goes to the keychain only, never to a file.
  Without a keychain those features can't be saved, and setup says why. Setup never shows them again.
- `statspad revoke ID` removes a screen; if it's connected, it's dropped at once.

## What each screen may do

Every screen has its own permissions (`view`, `media`, `remote`, `macros`, `assistant`, `admin`; see
[pairing.md](pairing.md#permissions)), checked on the PC for every message and request. New screens get `view` and
`media`.

- **Buttons send an ID.** The PC looks it up in the allowlist in `config.json` and runs that action. Nothing the
  tablet sends is run as a command. App launches use the path and arguments from the config, without a shell.
- **The PC lists, the tablet picks.** Sound outputs and windows are chosen by an id from a list the PC reads fresh
  at that moment; anything else is refused. Clipboard text is capped at 10,000 characters and only while the
  Clipboard switch is on.
- **Remote** is off until you switch it on, turns itself off after 2 minutes without input by default, and when the
  tablet that turned it on disconnects. It accepts bounded moves, clicks, scrolls and up to 200 characters of plain
  text, rate limited. It can't press shortcuts, and Windows doesn't let it unlock the PC.
- **Setup and Settings.** Before setup is done, the setup page works on the PC, or on a tablet with the one-time
  setup code. After that, a tablet needs `admin`, and the PC itself needs a one-time link from `statspad setup`, so
  another user or program on the PC can't change it. Until setup is finished, though, any client on loopback (any
  user or program on the PC, asking for `127.0.0.1`, `localhost` or `[::1]`) counts as the local user and can use the
  setup page. Finish setup soon after installing on a PC that other people log in to.
- **The to-do list.** A screen with only `view` can add, tick, move and delete to-do items. Only the owner's items and
  the PC's own go into Statsy's prompt; items from other screens and AI clients never do, including the ones Statsy
  adds when asked from a screen other than the PC's own.

## Statsy, the assistant

- **No tools.** Statsy can only *ask* for something, by writing `[[run:ID]]` or `[[todo:text]]` in its answer. The
  server checks each ID against the assistant's own allowlist (a subset of your buttons), runs at most 3 per
  answer, and runs a button only if the screen that asked also has `macros`.
- **Only a finished, clean answer counts.** Markers run only when the provider says the answer ended normally (its
  own stop reason, or the CLI's final result). A cut-off answer, a stream with errors, or anything that arrives after
  the end (more text, a second stop reason, a second result, a new turn) shows a note and runs nothing.
- **What it reads.** Statsy's snapshot of the PC includes to-dos only from the owner's screen and from Statsy
  itself; items added by other screens or by an AI app (MCP) stay out of the prompt. Text from outside (song titles,
  window names, events) can't contain `[[`.
- **Providers.** Ollama is reached only at `127.0.0.1:11434` (plain HTTP on loopback: other programs on this PC could
  read it, the network can't). OpenAI and Anthropic keys are read from the keychain for each request, sent only in
  the auth header to the provider's own HTTPS address, with redirects off. The provider's error text is never shown
  or logged; you get a fixed message by status code. Claude Code and Codex run headless with no tools, no MCP
  servers, none of your hooks or plugins, in a folder of their own, and with API-key variables removed. That
  folder (`.assistant` in the data folder) keeps the last instructions sent to them (`claude-system.md`,
  `codex-instructions.md`): Statsy's rules and the PC snapshot of the last question, such as to-dos, calendar
  titles and window titles. It stays readable to programs running as you.

## AI apps on the PC (MCP)

`statspad mcp` is off by default. It has its own key, signs in only from this PC, only after the PC proves it
paired that key, and may at most view and press macros. See [mcp.md](mcp.md).

## The installed app and updates

- **Install.** The Windows installer is per user (no admin): program files in `%LOCALAPPDATA%\Statspad`, the
  `statspad` command added to the user PATH, and, if you say yes, a `Run` value under HKCU for Start at sign-in. The
  uninstaller removes all three; with *Delete the application data* ticked it also runs `statspad purge --yes`
  (the data folder and the "Statspad" keychain entries). The installers aren't code-signed yet, so Windows and macOS
  warn on first open; compare the file with the release's `SHA256SUMS` (`install.ps1` and `install.sh` do).
- **Tray link.** The tray app and the server talk over a listener on 127.0.0.1 at a random port. Its address and a
  random 256-bit token reach the server only through the environment, never a file; every request must carry the
  token (compared in constant time), bodies are capped at 4 KB, and the link has three routes (hello, which also hands the
  owner token for the app window, update check, update install). A program running as you could read the server's environment, as it could your data folder.
- **Updates.** Only the tray app's updater (Tauri, `desktop/src-tauri/src/updates.rs`) installs anything. It asks
  at start, every 6 hours (unless *Check for updates automatically* is off) and on *Check for updates*, and reads `latest.json` from
  the GitHub release over https. The installer is used only if its minisign signature verifies against the public
  key built into the app, and the signature must name the version it signs, so an older signed installer can't be
  passed off as newer; it never installs an older version. The private key stays with the maintainer, outside the
  repository ([releasing.md](releasing.md)). Screens never trigger an install: only the setup page on the PC or a
  screen with the `admin` permission can, and only an update the updater already found and verified. The download
  waits in `%TEMP%\Statspad-<version>-updater-<random>` while the installer runs from there; the next start of the
  app removes such folders once they are an hour old.
- **Test builds** (the `test-updates` feature) also read `STATSPAD_UPDATE_URL` when it points at a loopback address
  and trust whatever key they were built with. Release builds don't contain that code, and the release workflow
  refuses to build with the TEST key.

## What it doesn't protect

- **Traffic on your network is plain HTTP.** Sign-ins are protected by the challenge above, but what the dashboard
  shows (stats, to-dos, now playing, chat) and the buttons pressed travel unencrypted. Use it only on a Wi-Fi you
  trust (your home network with WPA2 or better), not on guest, office, school, hotel or café Wi-Fi.
- **Programs running as you on the PC** can read your data folder and talk to the server over loopback; Statspad
  doesn't defend against malware already on the PC.
- **macOS permissions** (Accessibility for Remote, Automation for Media), from source, are given to the Python that
  runs Statspad, not to Statspad; see [platforms.md](platforms.md#macos-details).
- **The log** (`%APPDATA%\Statspad\logs\statspad.log`) records server events, including the first 60 characters of
  each voice transcript, so it can repeat what was said. Statspad doesn't write keys, pairing codes or request URLs
  there.
