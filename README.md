<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/press/statspad-icon-light.svg">
    <img alt="" src="docs/press/statspad-icon-dark.svg" width="96" height="96">
  </picture>
</p>

<h1 align="center">Statspad</h1>

<p align="center"><b>Your old tablet, now a live dashboard for your PC or Mac.</b><br>
System stats, media controls and a remote trackpad in the tablet's browser, over your home Wi-Fi.</p>

<p align="center">
  <a href="https://github.com/Bkapk/statspad/releases/latest"><b>Download for Windows</b></a> ·
  <a href="https://github.com/Bkapk/statspad/releases/latest"><b>Download for Mac</b></a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="docs/features.md">All features</a> ·
  <a href="docs/privacy.md">Privacy</a>
</p>

<p align="center"><sub>Free · Windows 10 or 11, 64-bit · macOS 14+ on Apple silicon · <a href="docs/install.md">install notes</a> (first-run warnings)</sub></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/press/devices-dark.png">
    <img alt="Statspad demo previews with made-up data: the app window on a Windows PC, the dashboard in a tablet-sized demo, and the same Home in a phone-sized demo" src="docs/press/devices-light.png" width="860">
  </picture>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/demo-dark.gif">
    <img src="docs/screenshots/demo-light.gif" width="760"
         alt="Statspad on a tablet with made-up data: skipping to a new track with new cover art, dragging the volume, swiping to live CPU and network graphs on System, then Now Playing, and opening the page menu to go back Home">
  </picture>
</p>

Free and open source. The tablet needs only a browser; on Android you can also [install it as an app](#the-android-app).
No telemetry or analytics. The dashboard is served by your computer. In this README, "the PC" means the Windows PC or Mac that runs Statspad. Two requests to the internet are on by default, the update check and the weather; both are listed under
[Privacy](#privacy).

## What's on the screen

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/press/features-dark.png">
    <img alt="Six features: System stats (CPU per thread, memory, network and disks), Now playing (artwork, play/pause and skip), Volume and output (volume, mute and switching speakers or headphones), Remote trackpad (pointer, click, scroll and type, off until you switch it on), Macro buttons (hotkeys, app launches and Lock PC from your own config) and Statsy, the assistant (type or talk, bring your own AI)." src="docs/press/features-light.png" width="860">
  </picture>
</p>

<details>
<summary>All features</summary>

- **System stats:** CPU per thread, memory, network and disks, about once a second.
- **Now playing:** artwork, play/pause and skip. Windows: Spotify, browser tabs and other apps that report playback. Mac: Spotify and Music.
- **Volume and output:** set the volume and mute. On Windows, also switch between speakers and headphones.
- **Remote trackpad:** move the pointer, click, scroll and type. Off until you switch it on, and off again after 2 idle minutes by default. On a Mac, it asks for Accessibility permission.
- **Macro buttons:** hotkeys, app launches, media keys and Lock PC. The PC runs only actions from your own config. Windows.
- **Statsy, the assistant:** type or talk. Bring your own AI: Ollama on the PC, your OpenAI or Anthropic key, or Claude Code or Codex.
- **GPU:** load, temperature and VRAM on NVIDIA cards; other cards through LibreHardwareMonitor. Windows.
- **Weather:** now, the next 10 hours and 7 days. The theme can follow sunrise and sunset.
- **Calendar and to-dos:** events from a private Google, iCloud or Outlook calendar link, and a to-do list kept on the PC.
- **Windows and clipboard:** bring an open window to the front, or send text to and from the clipboard (off until you turn it on). Windows.
- **Device batteries:** battery levels for Logitech mice and keyboards and the DualSense controller. Windows.
- **Night clock:** analog or digital, warm and dim after sunset, shifting a few pixels each minute against burn-in.
- **Your own Home layout:** arrange each screen's Home in the app on the PC. Tablets get landscape and portrait layouts, phones one of their own.
- **Modules:** each feature is a module. Switch one off and it does no work at all.
- **Pairing:** scan a QR code on the PC. The first screen needs your OK there. Each screen gets its own key and permissions.
- **Privacy:** no telemetry or analytics. The dashboard needs no account. By default the PC answers your local network and Tailscale, and refuses public addresses.

</details>

Every page comes in light and dark. Which features run on Windows and which on a Mac: [Where it runs](#where-it-runs).
The full list, and how Statspad compares with similar tools:
[docs/features.md](docs/features.md).

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/press/how-it-works-dark.svg">
  <img alt="Statspad runs on your PC or Mac: a tray or menu bar app and a local server on one port. A tablet or phone on the home Wi-Fi opens the dashboard in its browser. The PC, not the tablet, makes the internet requests. Weather and the update check are on by default. The rest only when you turn them on or use them, like a city search or Statsy. Full list: Privacy in the README." src="docs/press/how-it-works-light.svg" width="760">
</picture>

<!-- Fallback if the SVG doesn't render: replace the <picture> above with this block.
```mermaid
flowchart LR
  subgraph home["Your home network"]
    subgraph pc["Your PC or Mac"]
      tray["Statspad tray or menu bar app"] --- srv["Local server, one port"]
    end
    srv ---|"home Wi-Fi"| dev["Tablet or phone<br/>dashboard in its browser"]
  end
  srv -.->|"Weather and the update check<br/>are on by default"| net(("Internet"))
  srv -.->|"The rest only when you turn them on or use them,<br/>like a city search or Statsy.<br/>Full list: Privacy in the README"| net
```
-->

Statspad runs as a small app in the Windows tray or the Mac menu bar. It serves the dashboard to your tablet over your home network,
and the tablet opens it in its browser. Nothing has to be installed on the tablet. Each tablet or phone is paired once
and gets its own key and its own permissions.

## Where it runs

| | Needs |
|---|---|
| **PC: Windows** | Windows 10 or 11, 64-bit |
| **PC: Mac** | macOS 14 (Sonoma) or newer, Apple silicon (M1 or later) |
| **Screen** | A tablet or phone browser on the same Wi-Fi |
| **Android app (optional)** | Chrome 158 or newer on Android |

The dashboard is plain ES5 JavaScript with no frameworks, written for Safari back to iOS 9. Statsy listens through
the PC's microphone; the tablet's own microphone comes in a later version. If you use an old device, a
[device report](https://github.com/Bkapk/statspad/issues/new?template=device_report.yml) helps a lot.

| Feature | Windows | macOS |
|---|---|---|
| System stats, weather, calendar, to-dos, markets, clock, Statsy | ✓ | ✓ |
| Now playing | Any app in the Windows media session | Spotify and Music |
| Volume and mute | ✓ | ✓ |
| Switching the output device | ✓ | — |
| Remote trackpad and typing | ✓ | ✓, after you allow Accessibility |
| Macro buttons and Lock PC | ✓ | — |
| Open windows and clipboard | ✓ | — |
| Wireless-device batteries | ✓ | — |
| GPU | NVIDIA, others through LibreHardwareMonitor | — |
| Laptop battery | ✓ | ✓ |
| The app | Tray icon | Menu bar icon |
| Start at sign-in | ✓ | ✓ (a LaunchAgent) |
| Updates | Automatic checks on by default, signed updates | The same |
| API keys and calendar link | Windows Credential Manager | macOS login keychain |
| The PC's own pairing keys | Windows Credential Manager | A private file in the data folder, readable only by you |
| Data folder | `%APPDATA%\Statspad` | `~/Library/Application Support/Statspad` |

## Quick start

You need a Windows PC or a Mac, and a tablet or phone on the same Wi-Fi. A Windows PC also needs Microsoft Edge
WebView2, which the installer doesn't add; Windows 11 and updated Windows 10 usually have it. If the app window stays blank,
[install WebView2](https://developer.microsoft.com/en-us/microsoft-edge/webview2/).

1. **Install.** From the [latest release](https://github.com/Bkapk/statspad/releases/latest):
   - **Windows:** download the `Statspad-Setup-X.Y.Z.exe` installer and run it. It installs for your user only, with no admin
     rights. The installer isn't code-signed yet, so Windows may say *Windows protected your PC*: click **More info**,
     then **Run anyway**.
     [How to check the file first](docs/install.md#windows-the-installer).
   - **Mac:** download the `.dmg` (`Statspad-X.Y.Z-aarch64.dmg`), open it and drag Statspad to Applications. The app is
     signed with a stable self-signed identity (not an Apple Developer ID). macOS still warns on first open. The
     identity stays the same across updates, so keychain and permission grants should no longer need to be given again
     after each update. To get past the warning: Control-click Statspad in
     Applications, choose **Open**, then **Open** again. On recent macOS, if there's no Open button: try to open it once, then
     **System Settings → Privacy & Security**, scroll down to the message about Statspad, **Open Anyway**.
     [More in docs/install.md](docs/install.md#macos).
2. **Set up on the PC.** The Statspad window opens on setup: name the PC, pick the modules you want, and choose the
   weather place, a calendar link and Statsy's AI if you like. Starting at sign-in is on by default (the Windows
   installer asks first); switch off *Start Statspad when I sign in* on the last step if you'd rather start it
   yourself. When Windows asks about the firewall, allow **Private networks** only.
3. **Pair the tablet.** Scan the QR code on the *Pair* step with the tablet's camera, then approve the tablet on the
   PC. This first screen becomes the owner, with every permission. No camera? On the tablet, open the address shown
   under the code and type the 6-digit code. Approve only if the tablet and the PC show the same 4-digit check number.

On an iPad or iPhone you can add the dashboard to the Home Screen (Safari: Share → Add to Home Screen). The page asks
Safari to open it without the address bar.

On Android, install the app instead: see [The Android app](#the-android-app).

**Try it first:** `statspad demo` runs Statspad with made-up data in this PC's browser. It uses a temporary folder
that's deleted when it stops, answers this PC alone (127.0.0.1), blocks internet name lookups, and buttons, keys
and app launches print what they would do in the terminal instead of acting.

From source, the firewall in detail, ports and uninstalling: [docs/getting-started.md](docs/getting-started.md) and
[docs/install.md](docs/install.md).

## The Android app

With Chrome 158 or newer, Statspad installs on Android as an app with its own icon, full screen. There is no store, no
account and no certificate to set up:

1. Scan the PC's QR code and open it in Chrome. It goes straight to the app's install page.
2. Tap **Install**.
3. Open Statspad from its icon and tap **Allow** when Chrome asks about your local network. It pairs by itself; the
   very first screen still needs your OK on the PC.

The QR code keeps working for 10 minutes, so there is time to install. An app that is already installed picks up a new
scan by itself. The app finds the PC again
when its address or port changes, and opens without the internet. Its page comes from **go.statspad.app** (GitHub
Pages), because Chrome installs only HTTPS pages; your stats, controls and keys go only between the device and your PC. Prefer
no outside site at all? Tap *Use this browser* and everything comes from the PC.
[What that address can and can't do](docs/security.md#who-can-connect).

iPads, iPhones and other browsers work as before.

## Pairing, in short

- **The first screen needs your OK.** During setup, approve it on the PC. It becomes the owner, with every
  permission.
- **Later screens: one tap by link.** The QR code opens a one-time link that expires after 10 minutes. With
  *Ask me before a new device joins* off (the default), a screen that opens it pairs at once with View and Media
  only, and the PC lists it with an **Undo** button. Turn that switch on to approve every new screen.
- **Typed codes need a check.** A screen that types the 6-digit code sends a request with a 4-digit check number.
  Approve on the PC only if both screens show the same number. A code stops working after 10 wrong guesses.
- **Its own key.** Each screen gets its own 128-bit key. The PC doesn't store it: it derives it from a random value per screen
  and the PC's pairing secret (in the keychain on Windows and Linux, or a local file if no keychain works; on a Mac
  in a private file that only you can read, so macOS doesn't ask for your password after each update). The screen
  receives its key once while pairing (wrapped, when
  pairing by link), and each later sign-in answers a fresh challenge.
- **Permissions per screen.** Give a screen macros, the Remote, Statsy, or Settings and its own Home layout
  when you want it to have them. Revoke a screen and it's dropped at once.

Details and troubleshooting: [docs/pairing.md](docs/pairing.md).

## Screenshots

Made-up data from `statspad demo`: songs, places and numbers are invented. They follow your light or dark theme.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/press/screenshots-dark.png">
    <img alt="Five Statspad screens with demo data. Top row, on a tablet: Home, with now playing, system stats, volume, weather, markets, to-dos, open windows and device batteries; Now playing, with cover art, progress bar and skip, play/pause and volume buttons; System, with CPU, memory, GPU, network and disks and buttons for media, apps and shortcuts. Bottom row: the Remote screen on a phone, with a trackpad area, click buttons and a box to type text on the PC; and the Statspad app on the PC, showing the Home layout editor for a paired tablet." src="docs/press/screenshots-light.png" width="860">
  </picture>
</p>

Full-size images, every page at tablet and laptop sizes: [docs/screenshots](docs/screenshots/).

## Privacy

**No telemetry or analytics. The dashboard is served by your PC.** The dashboard needs no account. Your settings,
to-dos and the list of paired screens stay on the PC. By default the PC answers addresses on your local network
and Tailscale, and refuses public ones.

On by default, the PC makes two kinds of request to the internet:

- **Update check:** the installed app checks GitHub for a new version shortly after it starts, then every 6 hours.
  The check is a plain request for `latest.json`, with no ID. When there's a newer version, it downloads the
  update package in the background (the installer on Windows, an app archive on a Mac) and checks its signature. It installs only when you choose *Update ready, restart* in
  the tray or menu bar, or the one-click update in the app. Turn the check off in that menu or in Settings.
- **Weather:** the coordinates of your location (if you allow it in setup) or the city you picked go to
  Open-Meteo, or New York's until you pick one.

The optional [Android app](#the-android-app) loads its page from go.statspad.app on the Android device. Nothing about you or the
PC is sent there.

When you set them up or ask: your calendar link, Markets, the city search in setup, the Claude usage check and
Statsy. The Claude usage check is off until you turn it on in a screen's Settings; then, every 15 minutes, a short
instruction through your Claude Code asks for a one-word reply and reads your plan limits from Anthropic, and it counts toward your Claude usage.
A question to Statsy goes, with a snapshot of the PC, to the AI provider you selected; with no provider picked, Statsy uses the CLI
chosen in Settings (Claude Code by default). With Ollama, it stays on the PC.

Exactly what each request sends, and where: [docs/privacy.md](docs/privacy.md). How screens, keys and permissions
are protected: [docs/security.md](docs/security.md).

Traffic on your network is plain HTTP, so use Statspad on a Wi-Fi you trust and never forward its port on your
router.

## Questions

[docs/faq.md](docs/faq.md) answers these and more:

- Is it a second monitor? (No. It shows a dashboard instead of extending your desktop.)
- How is it different from a Stream Deck?
- Can the tablet run anything on my PC?
- Do I need an account, or the internet?
- Will my old tablet work?
- How do I keep the tablet on all day?

## Ideas for later

Not promises, and in no particular order. If one matters to you, say so in an
[issue](https://github.com/Bkapk/statspad/issues).

- A code-signed Windows installer, so SmartScreen stops warning
- Linux with OS controls
- Reaching your PC from outside your home Wi-Fi
- One screen for several PCs
- Themes
- More modules
- Settings that sync between screens

## Contributing

Bug reports and device reports help most right now: which PC, which tablet and browser, what worked and what
didn't. For code, read [CONTRIBUTING.md](CONTRIBUTING.md) first; a new dashboard feature is a
[module](docs/modules.md).

Before your first pull request is merged, you accept the [Contributor License Agreement](CLA.md). You keep the
copyright of your work. The agreement lets the maintainer also offer Statspad under other licence terms.

Security problems: please report them privately through
[GitHub private vulnerability reporting](https://github.com/Bkapk/statspad/security/advisories/new). We aim to reply
within 7 days. See [SECURITY.md](SECURITY.md).

## Licence

[GNU Affero General Public License v3.0 or later](LICENSE). See [CLA.md](CLA.md) and [TRADEMARKS.md](TRADEMARKS.md)
for contribution and name terms.

---

<p align="center">Made by <a href="https://weble.studio">Weble</a>.</p>

<sub>Not affiliated with Elgato, Apple or any other company named here. Stream Deck is a trademark of Elgato
(Corsair). iPad, Mac, macOS and Safari are trademarks of Apple Inc. Windows is a trademark of Microsoft.</sub>
