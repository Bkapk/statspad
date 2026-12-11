# Writing a module

Every Home tile and dashboard page that does work is part of a **module**: System, Media, Volume, Macros, Weather,
Calendar, To-dos, Markets, Statsy, Remote, Battery, Windows, Clipboard, Clock and the example Uptime. Home and Settings
belong to no module and always show. A module is a small manifest in one registry, `statspad/modules.py`
(`REGISTRY`). The manifest says what the module adds (pages and Home tiles), what it needs (platforms, packages,
config), which permissions a screen needs to use it, and which background tasks feed it. Every task the server
starts belongs to exactly one module: a background task from its manifest, or a request a screen started
(`modules.spawn`). Two tests in `tests/test_modules.py` enforce this:

- `StaticGuard` reads every file in `statspad/`. Any call that starts work running on after it
  (`create_task`, `ensure_future`, `run_in_executor`, `run_coroutine_threadsafe`, `to_thread`, `submit`, `Thread`,
  `Timer`) fails it unless it is passed to `modules.owned` / `server.pc_owned`, sits in `modules.spawn`, is an
  infrastructure site below, or is in the reviewed list `ALLOWED` (each site with its exact count per kind and who
  stops the work). A new call, or one more call at a listed site, fails until it is owned or added there.
  It covers direct and aliased calls and imports, and a start reached by name through `getattr`, `attrgetter` or
  `methodcaller` (a start's name as a string, or any name on asyncio, threading, a loop, an executor or a pool).
  It reads source, so it can't see a name built some other way at runtime (`eval`, a lookup table).
- `RealTasks` records every task and worker-thread call as the real server creates it, so even one that ends at
  once fails if no module owns it. It is the backstop for anything dynamic the static guard can't see.

**Infrastructure** is the short list of tasks that belong to no module, `modules.INFRASTRUCTURE`. Each one runs for
the PC itself, not for a feature, and no module switch stops it. A task is matched by its identity (file and
qualified function name), never by name alone: another task called `tick` is not the setup ticker.

| Started in | Task | What it does | How long |
|---|---|---|---|
| `discovery.py:announce` | `discovery.py:_follow` | re-announces the PC over mDNS when its LAN address changes (`"mdns": false` turns it off) | while the server runs |
| `onboard.py:code_ticker` | `onboard.py:code_ticker.<locals>.tick` | drops an expired setup code on time (it never makes a new one) | until first-run setup is done |
| `access.py:setup` | `access.py:kick` | closes the connections of a screen that was just revoked | a moment |

A new task outside a module must be added there, with its reason; both tests fail otherwise.

A module is either **off** (the user turned it off on the setup page; they can turn it back on there) or
**unavailable** (it can't run on this PC: another OS, a switch in config.json, a missing package). The setup page
shows an unavailable module greyed, with the reason (for example "Not on macOS yet"), and it can't be turned on.
In both cases:

- none of its tasks run: they are cancelled when it goes off, and none start while it stays off;
- nothing it pushes is cached or sent (`publish()` drops it), and a screen that connects gets nothing of it;
- the messages a screen sends to use it are refused (`{"type": "result", "ok": false, "error": "module off"}`), and
  Statsy's `[[run:...]]` and `[[todo:...]]` need Macros and To-dos on;
- the screen doesn't show its pages and tiles (the server lists them in `hello.hidden`).

**Work already in flight.** When a module goes off, its background tasks and the requests screens started for it
(`modules.spawn`: a media press and its follow-up reads, a chart, a volume change, a question to Statsy) are
cancelled; then the module releases what it holds (`server.ON_OFF`: Media stops its controller thread, Statsy stops
the reply being written and the voice conversation, Remote turns the trackpad off). Cancelling stops a task at its
next `await`. A call already handed to a worker thread (an HTTP request, a device read) can't be interrupted: it runs
to its end on that thread, and its outcome is thrown away. Every such await goes through one guard,
`modules.owned(app, id, awaitable)`. It reads the module's generation (bumped at every on/off change) when the work
starts. If the module went off, or off and on again, before the call returned, the guard raises `modules.Stale`
instead of returning the result **or raising the error**, and the caller sends, caches and reports nothing. So after
"off", at most the calls already running finish on their threads, and nothing of theirs reaches a screen, including
in the module's next on-period.

The example module **Uptime** (off by default) shows how long the PC has been on. It is about 20 lines, and the rest
of this page walks through it.

## The manifest

```python
Module("uptime", "Uptime", "How long the PC has been on", default_on=False,
       tiles=["uptime"], tile_sizes={"uptime": ("1x1", "2x1")}, pushes=["uptime"], tasks=["uptime"],
       run={"uptime": uptime_loop})
```

| Field | Meaning |
|---|---|
| `id` | Short a-z name, stable: `setup.json` stores on/off by id. |
| `name`, `desc` | Shown on the setup page. |
| `platforms` | `sys.platform` values it works on (`"win32"`, `"darwin"`, `"linux"`). Elsewhere: "Not on <OS> yet". Default: all. |
| `needs(app)` | Optional. Returns `None` when it can run here, else the reason ("Turned off in config.json", "Needs the hidapi package"). |
| `default_on` | On for a new install unless the user turns it off. |
| `pages` | Dashboard pages it adds (ids from `settings.PAGES`). A page two modules share shows while either is on. |
| `tiles` | Home tiles it adds. Built-in tiles have their sizes in `settings.TILES`. |
| `tile_sizes` | Sizes for a tile the module brings itself, in cells (columns × rows), e.g. `{"uptime": ("1x1", "2x1")}`. Allowed cells: `1x1`, `2x1`, `1x2`, `2x2`, `3x2`, `4x2`, `6x1`, `6x2` (`6` is full width). The first size is used when the tile is added. The tile draws one face per size in `web/index.html` (`TR`). |
| `perms` | Screen permissions its messages need (`view`, `media`, `remote`, `macros`, `assistant`, `admin`). |
| `messages` | WebSocket types a screen sends to use it (`None` = a button press). Each must be in `access.MSG_PERM`. |
| `pushes` | Message types its tasks publish. Each must be in `access.OUT_PERM`, or it reaches no screen. |
| `settings` | The `settings.json` keys it reads (documentation; `settings.py` validates them). |
| `tasks` | Background task names. |
| `run` | `{task name: async def task(app)}` for tasks the module brings itself. Built-in tasks live in `server.TASKS` / `server.FEEDS`. |

## Lifecycle

A task is an `async def task(app)` that loops until it is cancelled:

```python
async def uptime_loop(app):
    from .server import publish
    while True:
        await publish(app, uptime_msg())
        await asyncio.sleep(UPTIME_EVERY)
```

- **Start:** at server start, and whenever setup turns the module on, `server.sync_modules(app)` starts each task
  of every module that is on (`app["jobs"][name]`).
- **Stop:** when the module goes off (or the server stops) the task is cancelled. Don't catch
  `asyncio.CancelledError`; clean up in `finally` if you hold something. A task that ends by itself (a one-off
  warmup) is not started again until the module has been off and on.
- **A fetch outside a task** (a screen asks for something): read `modules.generation(app, id)` before the `await` and
  check `modules.still_on(app, id, gen)` after it, before you cache or send anything.
- **Blocking work** (a file, a device, an HTTP request) goes to a worker thread:
  `await asyncio.get_running_loop().run_in_executor(None, fn)`. The event loop must never wait. Outside your
  module's own task, wrap it: `await modules.owned(app, id, loop.run_in_executor(None, fn))`. Inside the task, add
  the site to `ALLOWED` in `tests/test_modules.py` with its reason (`StaticGuard`).
- **Errors:** catch them inside the loop, print one short line, wait, and try again. A task must never die.
- **Settings changes:** feeds whose inputs come from Settings (Weather's place, Markets' symbols) restart through
  `server.restart_job(app, name)`. That function checks the module first, so a Settings change never starts the
  work of a module that is off.

## Permissions

Two tables in `statspad/access.py` decide what a screen may do, and both deny anything they don't list:

- `MSG_PERM`: what a screen may send. Add your message types there with the permission they need, and list that
  permission in the manifest's `perms`.
- `OUT_PERM`: who receives what the PC pushes. Uptime is harmless, so `"uptime": "view"`. Anything personal (text,
  speech, the clipboard) needs a stronger permission.

The checks run in this order: signed in → the type is listed → the screen has the permission → the module is on.

## The screen

`web/index.html` must stay ES5 (it targets old Safari, down to Safari 9): `var`, `function`, no arrow functions, no `let`/`const`, no template
strings. `node tools/check_es5.js` checks it.

- Add the tile to `TILE` (title, icon, colour) and a renderer to `TR`. Uptime's renderer prints the time.
- Handle the pushed message in the socket's `onmessage` (`t === 'uptime'`), keep the data, and call `renderTile`.
- You don't hide anything yourself: the page reads `hello.hidden` and leaves out what modules that are off own.

## Testing

`tests/test_modules.py` covers every module:

- `Registry`: each manifest is complete, and its messages, pushes, permissions, pages and tiles match the tables
  above. A new module that forgets an `OUT_PERM` entry fails here.
- `Work`: every task and feed is replaced by a counter. All modules off → zero calls. Each module turned on runs
  only its own tasks, and turned off again it stops, with no further calls. Weather and Markets off → zero
  fetches, even after a Settings change.
- `RealTasks`: the real loops with a screen connected. Every module off → no statspad task runs at all; every
  module on → every running task belongs to a module. A loop started anywhere else fails here.
- `StaticGuard`: every call site in `statspad/` that starts a task, a worker-thread call or a thread is owned,
  infrastructure, or listed with its reason.
- `SpeechWarmup`, `LateResults`: Statsy's voice warmup follows the module; a chart fetch that finishes after
  Markets went off is neither cached nor sent, and `publish()` drops the messages of a module that is off.
- `Screen`: `hello.hidden`, the refused messages, the connect-time replay, Statsy's markers, and the example
  module's tile and data.

Run `.venv\Scripts\python -m unittest tests.test_modules`, then the whole suite, `node tools/check_es5.js` and
`node tools/test_connect.js`.

## Checklist for a new module

1. The manifest in `REGISTRY` (and its `needs` if it depends on a package or config).
2. Its task: in `run` for a module of its own, or in `server.TASKS`.
3. `MSG_PERM` / `OUT_PERM` entries for its messages.
4. The tile or page in `web/index.html` (ES5).
5. Tests in `tests/test_modules.py` pass unchanged; add one for the module's own behaviour.
