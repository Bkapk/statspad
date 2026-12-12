# AGENTS.md

For people and coding agents working on Statspad. Read this before changing anything; `README.md` is the user
guide, `docs/` has the details.

## Hard rules

These are not style preferences. A change that breaks one is wrong even if every test passes.

- **No telemetry.** Statspad never reports anything about its users anywhere: no analytics, crash reporting or
  update pings. The only outbound requests are the ones a user turned on (weather, markets, calendar, usage, the
  AI provider they picked), the tray app's update check (latest.json only; on by default, off with its
  *Check for updates automatically* switch) or a click (*Check for updates* in the tray).
- **One updater, signed.** Only the tray app's Tauri updater downloads or runs an installer, and only one whose
  minisign signature verifies against the built-in key. The server relays (`statspad/shell.py`); it never fetches
  or starts an installer itself. Signing keys never go in the repository.
- **LAN only.** The server answers private, link-local and Tailscale addresses only, checks `Host` and `Origin`, and
  is plain http on one port (`docs/security.md`). The one other origin is the Android app's (`access.APP_ORIGIN`), for
  the routes in `access.APP_PATHS` only. Don't add a listener, a tunnel or a cloud relay. New
  local listeners (like an HTTP transport for MCP) bind to loopback and require a key.
- **Secrets in the keychain.** API keys (OpenAI, Anthropic) and the calendar link live only in the OS keychain
  (`pairing.Secrets`); they are never written to `config.json`, `setup.json`, logs, error messages or anything sent to
  a screen. Pairing keys use the keychain too, with a private file in the data folder only when the keychain is off; on macOS
  they always live in that file (0600), so an update doesn't make the keychain ask for the login password.
- **ES5 for old Safari.** `web/index.html` and `web/setup.html` target Safari 9 (an original iPad mini; the device
  test is still to come, so don't claim it works there): strict ES5, no build
  step, no `let`/`const`, arrow functions, template strings, classes or `fetch` (XMLHttpRequest).
  `node tools/check_es5.js` checks the syntax; test on the device for APIs Safari 9 lacks.
- **Nothing from a screen runs as a command.** A screen sends ids; the PC looks them up in its own allowlist. The
  same goes for Statsy's `[[run:]]` / `[[todo:]]` markers and the MCP tools.
- **Off means off.** A module that is off starts no task, thread, fetch or process (see *Modules* below).
- **Native OS code lives in `statspad/platform/`** only. The rest of `statspad/` asks the adapter.
- **A taken port never stops Statspad** (`statspad/ports.py`, rules PORT-1..PORT-7 in `docs/install.md#port`): the
  saved port, else the next free one in 8790-8799, else any free port, saved so screens keep their origin. Port
  **8765** (used by another app on many PCs) is never bound, probed or touched, not even in tests. Nothing shows or hardcodes
  8790 where the real port belongs: the tray, `statspad status`, setup, QR and links take it from the server.

## Layout

    statspad/            the server and the `statspad` command
      server.py          HTTP + WebSocket server, message handling, background loops
      cli.py             `statspad` (run, start, stop, status, setup, autostart, pair, screens, revoke, mcp)
      modules.py         the module registry: what each module owns (tasks, pages, tiles, messages, settings)
      access.py          sign-in, the permission table, LAN/Host/Origin checks, PC-only admin routes
      pairing.py         screens, keys, permissions, secrets (keychain)
      onboard.py         first-run setup and its API (/setup/api/...)
      assistant.py       Statsy: prompt, history, action allowlist, markers; the Claude Code / Codex CLI path
      providers.py       Statsy's HTTP providers: Ollama, OpenAI, Anthropic
      mcp.py             `statspad mcp`, the MCP server over stdio (docs/mcp.md)
      shell.py           the server's side of the loopback link to the tray app
      updates.py         the tray app's update state (switch included) shown, one-click install relayed (no check of its own)
      platform/          OS adapters: windows*.py, macos.py, other.py
      feeds.py media.py pc.py voice.py tts.py remote.py battery.py todo.py settings.py discovery.py paths.py
    web/index.html       the dashboard (one file, ES5)
    web/setup.html       the setup page (one file, ES5)
    desktop/src-tauri/   the tray app (Rust, Tauri): runs the server, tray menu, Start at sign-in, the updater
    packaging/           PyInstaller spec, build.ps1 (Windows installer), build.sh (macOS)
    tests/               unittest suite
    tools/               check_es5.js, test_connect.js, live_check.py, shot.js, release_check.py, release_notes.py
    docs/                modules.md, platforms.md, mcp.md, device-test.md, releasing.md

## Run and test

    uv sync
    uv run statspad                                    # the server, default port 8790

    .venv\Scripts\python -m unittest discover -s tests -t .     # the whole suite (macOS: .venv/bin/python)
    node tools/check_es5.js                            # both pages parse as ES5
    node tools/test_connect.js                         # the page's address helpers
    node tools/android_app_check.js                    # headless: the Android app, install to pairing (Chrome 158+)
    node tools/port_move_check.js                      # headless: the port moves, a paired screen follows (playwright-core)
    cd desktop/src-tauri && cargo clippy --all-targets && cargo test   # the tray app (needs Rust)

Run the suite before every commit. For a manual server, use a temp data folder and stand-ins so nothing touches the
real PC: `STATSPAD_DATA=<temp> STATSPAD_FAKE_PC=1 STATSPAD_NO_BROWSER=1 STATSPAD_KEYRING=off`, and a port that isn't
in use (`STATSPAD_PORT`). Tests never press keys, create a scheduled task or LaunchAgent, or call a paid API: OS
calls and HTTP APIs are mocked.

## Modules

Every feature is a module in `modules.REGISTRY` (`docs/modules.md`). Background work is started only through
`modules.spawn` / `modules.owned`, so turning a module off cancels it. Two tests guard this:

- `tests/test_modules.py` `StaticGuard` reads the source and fails on any task, thread or executor call started
  outside module control (reviewed exceptions are listed in `ALLOWED`).
- `RealTasks` and `Work` run the server with every module off and count what starts: it must be nothing.

`tests/test_platform.py` `PlatformBoundary` fails when native OS code appears outside `statspad/platform/`.

## Conventions

- Small, focused changes; match the file you're in. Python 3.10+, standard library and the existing dependencies
  (aiohttp, psutil, ...); add a dependency only with a reason.
- Failures are explicit: an OS or network operation returns ok, absent or failed with a reason, never a guess.
- User-facing text is short, plain English, and says what to do next.
- New behaviour gets a test, including the failure path.
