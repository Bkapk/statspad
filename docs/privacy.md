# Privacy

No telemetry or analytics. The dashboard is served by your PC and needs no account. On this page, "the PC" means
the Windows PC or Mac that runs Statspad.

**On by default, the PC makes two kinds of request to the internet:** the update check (GitHub) and the weather
(Open-Meteo). Everything else on this page happens when you set it up or ask, including the Claude usage check,
which is off until you turn it on. Below: what each request sends, where, and how
to switch it off.

## Requests from the PC to the internet

| Feature | On by default? | When | What is sent | To whom |
|---|---|---|---|---|
| Update check (installed app) | Yes | Shortly after the app starts, then every 6 hours. A failed check is tried again later | A plain request for `latest.json`, with no ID and no query string. When there's a newer version, a plain request for the update package it names: the Windows installer, or the Mac updater archive (`.app.tar.gz`). The Mac `.dmg` is only the manual download | GitHub, which sees what any web request shows (your IP address and the updater's standard headers) |
| Weather forecast | Yes | Every 10 minutes while Weather is on | The latitude and longitude of your location (if you allowed it in setup) or of the city you picked, or New York's until you pick one | [Open-Meteo](https://open-meteo.com) |
| City search | You start it | When you search for a city in setup or Settings | Your search text | [Open-Meteo](https://open-meteo.com) |
| Calendar | Only with a link | Every 10 minutes, once a calendar link is set | A request to your private calendar link | Your calendar provider |
| Markets | No | Every minute while a market is open, else every 10 minutes, if Markets is on and your watchlist has symbols | The symbols, for quotes and charts; a currency pair when Yahoo's quote fails | Yahoo Finance; [Frankfurter](https://frankfurter.dev) |
| Claude usage | No. Off until you turn it on in a screen's Settings | Every 15 minutes by default (you can pick 5, 10, 15, 30 or 60 minutes), and when you refresh | Statspad runs your Claude Code on its smallest model with a short instruction that asks for a one-word reply, so Anthropic reports your plan limits. It runs under your Claude Code sign-in and counts toward your Claude usage | Anthropic |
| Statsy | When you ask | Each typed question or voice turn | Your question and a snapshot of the PC (listed below) | The provider you selected in setup: Ollama keeps it on the PC; your own key sends it to OpenAI or Anthropic. With no provider picked, Statsy uses the CLI set in Settings, Claude Code by default, which sends it to Anthropic (or OpenAI for the Codex CLI) under the account that CLI is signed in with |
| Custom transcription | No | Each voice turn, if you set a different transcription URL in `config.json` | The recorded audio of that turn | The server at that URL |

Weather, calendar and Markets requests identify themselves as Statspad in their User-Agent.

In setup on the PC, *Use my location* asks the browser for your location. That goes through your browser's or
operating system's location service, not through Statspad.

Codex usage is read from the Codex CLI's log files on the PC. Nothing is sent for it.

### The Android app

The installable Android app's page comes from go.statspad.app, hosted on GitHub Pages. Installing or opening it asks
that site for the page's files, so GitHub sees the device's IP address, as with any website; installing also involves
Chrome and Google. The page sends nothing about you or the PC there: stats, the pairing link and the screen's key go
only between the device and your PC. Don't want that? Choose *Use this browser*: the page then comes from your PC.

### Updates

The installed app checks shortly after it starts and then every 6 hours. A newer version is downloaded and checked
in the background, and the tray or menu bar says *Update ready, restart*. Nothing installs until you choose that, or the
one-click update in the app. Automatic checks are on by default; turn them off in the tray or menu bar menu, or in Settings. *Check for updates* in that menu still checks when you ask.

An update installs only if its signature matches the key built into the app and names the version it signs, so an
older or altered update package is refused. More in [security.md](security.md#the-installed-app-and-updates).

## What stays on the PC

By default the PC accepts non-public connections (your local network, link-local addresses and Tailscale) and
refuses public ones. A setting in `config.json` can lift that, and the server then warns on every start. Never forward Statspad's port on
your router.

**Stored on the PC** in `%APPDATA%\Statspad` on Windows or `~/Library/Application Support/Statspad` on a Mac: your settings, to-dos, macro buttons, the list of paired screens and
the log.

- **The PC's own keys.** The pairing secret, the admin key and the MCP client key live in the keychain: Windows
  Credential Manager on Windows. With no working keychain there, these three fall back to a local `.secrets.json` in the same folder.
  On a Mac they are always in that file, readable only by you.
- **Screen keys.** The PC doesn't store them. It derives each one when needed from a per-screen salt and the
  pairing secret above. Each paired browser saves its own key locally.
- **What you type in.** The calendar link and API keys are kept only in that keychain. Without a
  working keychain they can't be saved: new entries are never saved to a file, and setup never shows them again.
  A `.secrets.json` from an older version is moved into the keychain when one works. Without a keychain it stays
  on disk, unused, and Statspad warns you so you can delete it.
- **What screens see.** The PC serves your settings, to-dos and live stats to paired screens, each within its own
  permissions. Statsy's conversation is shared with every screen that has the `assistant` permission.

**The log** (`logs/statspad.log` in that folder) records server events, including the first 60 characters of each
voice transcript. Statspad doesn't write keys, pairing codes or request URLs there.

## What Statsy receives with each question

When Statsy uses a provider outside the PC, each question sends:

- your typed question or voice transcript, and the recent turns of the conversation;
- the IDs and labels of the actions you set up for the assistant (it can run one only when the asking screen has the
  `macros` permission);
- the date and time, and the name you set;
- CPU, memory, GPU and uptime;
- what's playing (title, artist, app, playback state), the volume, mute status and output name;
- weather, and market and AI-usage summaries;
- to-dos from the owner's screen and the PC itself (not from other screens), and calendar event titles, times and
  locations;
- open window titles (when the Windows tile or page is on) and device batteries.

With Claude Code or the Codex CLI, the PC also writes that snapshot and the action list to a local file in the data
folder (`.assistant\`), overwritten with each question.

## Voice

Statspad keeps raw microphone audio in memory and never writes it to disk. There are two modes:

- **Hold to talk:** the PC's microphone records while you hold the button, up to 30 seconds per recording.
- **Conversation mode:** the microphone stays open between turns until you press Stop, the tablet disconnects, or no
  one speaks for 2 minutes (the default). The PC cuts what it hears into utterances and transcribes only those.
  While a reply is being prepared or spoken, the microphone input is dropped.

The audio goes to a speech-to-text server on the PC itself: OpenWhispr's local whisper server on `127.0.0.1`, or the
whisper program it installed, which Statspad starts on `127.0.0.1` when needed. If you set a different transcription
URL in `config.json`, the audio is sent to that server whenever it's reachable. If it's unreachable, Statspad tries a
local engine if one is available.

**Spoken replies** are made on the PC, with a Piper voice if you've downloaded one (an optional, manual download) or,
on Windows, with Windows' own voices. If neither works, the tablet's browser reads the reply aloud with its own voice.

## Switching things off

Each feature is a module. A module you switch off (in setup, or later in the Statspad app on the PC) does no work:
its tasks stop and it makes no requests. Removing the calendar link or the Markets symbols also stops those
requests. Turn the Claude usage check on or off in *Settings › AI usage › Claude limits* on a screen with the `admin`
permission. The update check: the tray or menu bar menu, or Settings.
