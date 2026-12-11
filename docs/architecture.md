# Architecture

Statspad is one Python process on the PC and two HTML pages it serves. No build step for the pages, no framework, no
database. The installed app adds a small tray app (Rust, Tauri) that starts that process and updates it.

```mermaid
flowchart LR
  subgraph PC
    TR[tray app<br>desktop/, Tauri] -->|starts, stops via stdin| S
    S -->|loopback link, token| TR
    TR -->|Check for updates, signed| GH((GitHub release:<br>latest.json + installer))
    S[statspad server<br>aiohttp, one port] --- M[modules<br>stats, media, weather...]
    S --- P[platform adapter<br>Windows / macOS / other]
    S --- A[Statsy<br>assistant.py, providers.py]
    S --- K[(data folder<br>+ OS keychain)]
    MCP[statspad mcp<br>stdin/stdout] -->|loopback, own key| S
  end
  T[tablet browser<br>web/index.html] <-->|http + WebSocket on the LAN| S
  B[PC browser<br>web/setup.html] -->|loopback| S
  M -->|optional feeds| I((internet:<br>Open-Meteo, calendar,<br>markets, AI provider))
```

## The pieces

| Part | Where | What it does |
|---|---|---|
| Server | `statspad/server.py` | aiohttp app: serves the pages, the WebSocket, the HTTP routes, starts and stops module jobs, runs actions |
| Command | `statspad/cli.py` | `statspad`: run, start/stop in the background, status, autostart, setup, pairing and screens, `mcp`, `demo` |
| Access | `statspad/access.py`, `pairing.py` | Network, Host and Origin checks, pairing codes, per-screen keys and permissions, challenge sign-in, keychain secrets |
| Setup | `statspad/onboard.py`, `web/setup.html` | First-run setup and its one-time code, module choices, links and keys, pairing, autostart |
| Modules | `statspad/modules.py`, `docs/modules.md` | Each feature is a module with a manifest: its jobs, pages, tiles and messages. A module that is off has no running job |
| Platform | `statspad/platform/` | Every OS call lives here, one adapter per OS. The rest of the code is platform-neutral ([platforms.md](platforms.md)) |
| Feeds | `statspad/feeds.py` | Weather (Open-Meteo), markets, calendar (ICS), AI usage limits |
| Statsy | `statspad/assistant.py`, `providers.py` | The prompt and its snapshot, the CLI bridge (Claude Code, Codex) and the HTTP providers (Ollama, OpenAI, Anthropic), marker checks |
| Voice | `statspad/voice.py`, `tts.py` | The PC's microphone, local speech to text through whisper, spoken replies |
| Discovery | `statspad/discovery.py` | Announces `statspad-<pc>.local` on the LAN (mDNS) |
| MCP | `statspad/mcp.py` | The MCP server for AI apps on the same PC ([mcp.md](mcp.md)) |
| Demo | `statspad/demo.py` | `statspad demo`: made-up data, no network, a temporary folder |
| Dashboard | `web/index.html` | The tablet page: one file of ES5 JavaScript, CSS and inline SVG, written for older Safari |
| Tray app | `desktop/src-tauri/` | The installed app (`statspad-app`): one copy per user, the tray menu, runs the server and restarts it if it exits, Start at sign-in, the updater |
| Tray link | `statspad/shell.py`, `desktop/src-tauri/src/link.rs` | The loopback link between them: an HTTP listener of the tray app on 127.0.0.1 at a random port, with a random token, both passed to the server in its environment |
| Updates | `desktop/src-tauri/src/updates.rs`, `statspad/updates.py` | The tray app's Tauri updater, on by default: it checks at start and every 6 hours, downloads and verifies (minisign) in the background and says "Update ready, restart". One on/off switch, the tray's tick (a Settings and setup switch is planned: the server will relay it to the tray). The server shows the tray's state and relays the one-click install, which asks the release feed again first; it never asks GitHub itself ([releasing.md](releasing.md)) |
| Packaging | `packaging/`, `.github/workflows/release.yml` | PyInstaller builds the server into one folder; Tauri bundles it with the tray app into the NSIS installer (Windows) or the `.app` and `.dmg` (macOS) |

### The installed app

The tray app starts the server (`server\statspad.exe run`, no console window) with the loopback link's address and
token in its environment, and treats it as running once the server says hello over the link. It stops the server by
closing its stdin (a clean shutdown), then ends it if it doesn't exit in time, so quitting leaves no server behind.
The server can't start an installer: for the one-click update it asks the tray app, which checks, downloads, verifies
the signature, stops the server and runs the installer with `/UPDATE`. The `statspad` command on the PATH is the same
server program; its `start`, `stop` and `autostart` hand over to the tray app.

## How a screen talks to the PC

1. The page loads from the PC over plain http on the LAN.
2. It opens a WebSocket. The PC sends a random challenge; the page answers with an HMAC-SHA256 signature made with
   its key. The PC derives the same key from its own secret and the screen's salt and checks it.
3. The PC pushes state as JSON messages (`stats` about once a second, `media`, `weather`, `todo`, `usage` and
   others) only for modules that are on. The page sends small commands (`{"action": "play_pause"}`, `volume`,
   `ask`), each checked against that screen's permissions.
4. If the connection drops, the page reconnects, and if the PC's address changed it searches for it and accepts only
   an address that signs a fresh challenge ([pairing.md](pairing.md#finding-the-pc-again)).

## Data on disk

All in one per-user folder (`%APPDATA%\Statspad` on Windows): `config.json` (your buttons and starting values),
`settings.json` (what you change in Settings), `setup.json`, `pairing.json` (screens and their salts, never keys),
`todo.json`, `logs\`, `voices\` and `.assistant\` (the folder the CLI assistant runs in; it keeps the last
instructions and PC snapshot sent to Claude Code or Codex). Secrets live in the
OS keychain ([security.md](security.md#pairing-and-keys)).

## Tests

`tests/` holds the unit and HTTP/WebSocket tests (`python -m unittest discover -s tests -t .`); they never press
keys or move the pointer. `tools/check_es5.js` checks that both pages parse as strict ES5, and
`tools/test_connect.js` checks the page's address and reconnect helpers. CI runs these on Windows and macOS, plus
pyflakes and a secret scan. `tools/demo_shots.js` and `tools/demo_gif.js` make the screenshots and the GIF from the
demo.
