# SPDX-License-Identifier: AGPL-3.0-or-later
"""Modules: every dashboard feature as a small manifest, in one registry (how to write one: docs/modules.md).

A module owns pages, Home tiles, the WebSocket messages a screen sends to use it, the messages the PC pushes for it,
and the background tasks that feed it. While a module is off (setup) or can't run here (platform, config, a missing
package), none of its tasks run, its messages are refused, and the screen hides its pages and tiles.

The server starts and stops the tasks (server.sync_modules); a task is an `async def task(app)` that loops until it
is cancelled. Most built-in tasks live in server.py (named in `tasks`, looked up in server.TASKS); a module can bring
its own in `run` (see UPTIME below).
"""
import asyncio
import sys
import time

import psutil

PLATFORMS = ("win32", "darwin", "linux")
PERMS = ("view", "media", "remote", "macros", "assistant", "admin")      # pairing.PERMS


class Module:
    """id: short a-z name, stable (saved in setup.json). name, desc: shown on the setup page.
    platforms: sys.platform values it works on; elsewhere it shows "Not on <OS> yet" and can't be turned on.
    needs(app): None when it can run here, else the reason (a config switch, a missing package).
    default_on: on for a new install unless the user turns it off.
    pages, tiles: the dashboard pages and Home tiles it adds (a page or tile two modules share shows while either is
    on). tile_sizes: sizes for a tile that isn't one of settings.TILES' built-in ones, in cells
    ("2x1"; small, medium or large still work).
    perms: the screen permissions its messages need (checked against access.MSG_PERM by the tests).
    messages: WebSocket types a screen sends to use it (None = a button press); refused while it's off.
    pushes: message types its tasks publish (each needs an access.OUT_PERM entry).
    settings: the settings.json keys it reads (documentation; Settings validates them).
    tasks: background task names, started while the module is on and cancelled when it goes off.
    run: {task name: async def task(app)} for tasks the module brings itself."""

    def __init__(self, id, name, desc, platforms=PLATFORMS, needs=None, default_on=True, pages=(), tiles=(),
                 tile_sizes=None, perms=("view",), messages=(), pushes=(), settings=(), tasks=(), run=None):
        self.id, self.name, self.desc = id, name, desc
        self.platforms, self.needs, self.default_on = tuple(platforms), needs, default_on
        self.pages, self.tiles, self.tile_sizes = list(pages), list(tiles), dict(tile_sizes or {})
        self.perms, self.messages, self.pushes = tuple(perms), tuple(messages), tuple(pushes)
        self.settings, self.tasks, self.run = tuple(settings), tuple(tasks), dict(run or {})

    def manifest(self):
        """The public part (the setup API and `statspad` docs show it); no functions."""
        return {"id": self.id, "name": self.name, "desc": self.desc, "platforms": list(self.platforms),
                "pages": self.pages, "tiles": self.tiles, "perms": list(self.perms), "settings": list(self.settings),
                "tasks": list(self.tasks), "default_on": self.default_on}


# ---------- what each built-in needs besides its platform ----------
def _cfg_off(app, key):
    return app["cfg"].get(key, True) is False


def _media(app):
    return "Turned off in config.json" if _cfg_off(app, "media") else None


def _volume(app):
    if app.get("audio"):
        return None
    if _cfg_off(app, "pc"):
        return "Turned off in config.json"
    from . import platform
    return platform.features().AUDIO_NEEDS


def _battery(app):
    if app.get("battery") is not None:
        return None
    if _cfg_off(app, "battery"):
        return "Turned off in config.json"
    return "This Mac has no battery" if sys.platform == "darwin" else "Needs the hidapi package"


def _wins(app):
    if app.get("wins"):
        return None
    return "Turned off in config.json" if _cfg_off(app, "pc") else "Not available on this PC"


def _clip(app):
    if app.get("clip"):
        return None
    return "Turned off in config.json" if _cfg_off(app, "pc") else "Not available on this PC"


def _remote(app):
    """Config first; then the input adapter's reason (macOS: Accessibility permission or the Quartz package)."""
    if _cfg_off(app, "remote"):
        return "Turned off in config.json"
    return getattr(app.get("remote"), "reason", None)


def _assistant(app):
    return "Turned off in config.json" if (app["cfg"].get("assistant") or {}).get("enabled", True) is False else None


# ---------- the example module (docs/modules.md walks through it) ----------
UPTIME_EVERY = 60


def uptime_msg():
    boot = psutil.boot_time()
    return {"type": "uptime", "boot": boot, "up": max(0, int(time.time() - boot))}


async def uptime_loop(app):
    """Publishes how long the PC has been on, once a minute. Nothing else: no threads, no network."""
    from .server import publish                       # server imports this module; import late
    while True:
        await publish(app, uptime_msg())
        await asyncio.sleep(UPTIME_EVERY)


def _updates():
    from . import updates                     # updates imports server late; keep the registry import-light
    return updates


WIN = ("win32",)
WIN_MAC = ("win32", "darwin")     # with a macOS adapter (statspad/platform/macos.py)
REGISTRY = [
    Module("system", "System", "CPU, memory, GPU, network and disks", pages=["system"], tiles=["stats"],
           pushes=["stats"], tasks=["stats", "gpu"]),
    Module("media", "Media", "Now playing with play, pause and skip", platforms=WIN_MAC, needs=_media,
           pages=["media"], tiles=["media"], perms=["view", "media"], messages=["media"], pushes=["media"],
           tasks=["media"]),
    Module("volume", "Volume", "PC volume, mute and sound output", platforms=WIN_MAC, needs=_volume,
           tiles=["volume", "audio"], perms=["view", "media"], messages=["volume", "mute", "audio_out", "audio"],
           pushes=["audio"], tasks=["audio"]),
    Module("macros", "Macros", "Your buttons: hotkeys, apps, Lock PC", platforms=WIN_MAC, tiles=["lock"],
           perms=["macros"], messages=[None]),
    Module("weather", "Weather", "Now, 10 hours and 7 days", pages=["weather"], tiles=["weather"],
           pushes=["weather"], settings=["location", "units"], tasks=["weather"]),
    Module("calendar", "Calendar", "Upcoming events from a calendar link", pages=["today"], tiles=["today"],
           pushes=["calendar"], settings=["calendar"], tasks=["calendar"]),
    Module("todos", "To-dos", "A to-do list kept on the PC", pages=["today"], tiles=["today"], messages=["todo"],
           pushes=["todo"], tasks=["todo"]),
    Module("markets", "Markets", "Stocks and currencies, up to 8 symbols (coming soon)", default_on=False,
           pages=["markets"], tiles=["markets"], messages=["chart"], pushes=["markets"], settings=["markets"],
           tasks=["markets"]),
    Module("assistant", "Statsy", "Ask Statsy by typing or with the PC's microphone", needs=_assistant,
           pages=["assistant", "usage"], tiles=["talk"], perms=["view", "assistant"],
           messages=["ask", "chat_clear", "voice", "conv", "mics", "usage_refresh"],
           pushes=["usage", "chat_user", "chat_partial", "chat_done", "chat_history", "conv", "voice_state",
                   "voice_text", "voice_level", "say", "mics", "tts"],
           settings=["assistant", "usage", "voice"], tasks=["usage", "tts"]),
    Module("remote", "Remote", "The tablet as the PC's trackpad", platforms=WIN_MAC, needs=_remote, pages=["remote"],
           perms=["view", "remote"], messages=["remote"], pushes=["remote"], settings=["remote"], tasks=["remote"]),
    Module("battery", "Battery", "Battery of a laptop, wireless mice, keyboards and controllers", platforms=WIN_MAC,
           needs=_battery, tiles=["battery"], pushes=["battery"], tasks=["battery"]),
    Module("windows", "Windows", "The PC's open windows; tap one to switch", platforms=WIN_MAC,
           needs=_wins, tiles=["windows"], perms=["view", "remote"], messages=["windows", "focus"],
           pushes=["windows"], tasks=["windows"]),
    Module("clipboard", "Clipboard", "Share text with the PC's clipboard", platforms=WIN_MAC,     # + Settings switch
           needs=_clip, tiles=["clipboard"], perms=["remote"], messages=["clipboard"], pushes=["clipboard"],
           settings=["features"], tasks=["clipboard"]),
    Module("clock", "Clock", "Analog or digital, warm at night", pages=["clock"], settings=["clock"]),
    Module("uptime", "Uptime", "How long the PC has been on", default_on=False,
           tiles=["uptime"], tile_sizes={"uptime": ("1x1", "2x1")}, pushes=["uptime"], tasks=["uptime"],
           run={"uptime": uptime_loop}),
    # AI apps on this PC through `statspad mcp` (docs/mcp.md). No tasks and no listener of its own: while it's off,
    # an MCP client can't sign in and an open one is refused (access.allows), so its tools list is empty.
    Module("mcp", "AI clients (MCP)", "Let an AI app on this PC read stats and to-dos and press your macros",
           default_on=False),
    # Shows the tray app's update state on screens and relays a person's Check now, Restart and on/off switch to it
    # (statspad/updates.py). It asks only the tray, over the loopback link: never GitHub. The tray app's own updater
    # does the checking (on unless the person turns it off there or here).
    Module("updates", "Updates", "Show when a newer Statspad is ready and restart into it from a screen",
           perms=["view", "admin"], messages=["update"], pushes=["update"], tasks=["update"],
           run={"update": lambda app: _updates().check_loop(app)}),
]
BY_ID = {m.id: m for m in REGISTRY}
IDS = [m.id for m in REGISTRY]
OFF_BY_DEFAULT = {m.id for m in REGISTRY if not m.default_on}


def os_name(platform=None):
    p = platform or sys.platform
    return "Windows" if p == "win32" else "macOS" if p == "darwin" else "this OS"


def support(app, m, platform=None):
    """None when module m can run on this PC, else the reason it can't (shown greyed on the setup page)."""
    p = platform or sys.platform
    if p not in m.platforms:
        return "Not on %s yet" % os_name(p)
    return m.needs(app) if m.needs else None


def is_on(app, mid):
    """Chosen in setup (or on by default) and able to run here."""
    m = BY_ID.get(mid)
    if not m:
        return False
    chosen = app["onboard"].state.modules.get(mid, m.default_on)
    return bool(chosen) and support(app, m) is None


def generation(app, mid):
    """Counts each time module mid was turned on or off. Work that awaits (a fetch on a worker thread) reads it
    before and checks it after with still_on(): a result from an earlier on-period is dropped, never cached or sent."""
    return app["rt"].setdefault("module_gen", {}).get(mid, 0)


def still_on(app, mid, gen):
    return is_on(app, mid) and generation(app, mid) == gen


# Tasks that belong to no module (docs/modules.md, "Infrastructure"): they run for the PC itself, not for a feature.
# Matched by identity, never by name alone: "file:function that starts it" (the static guard in tests/test_modules.py
# checks every call site) -> ("file:qualified name of the task's coroutine" (RealTasks checks every task at runtime),
# why).
INFRASTRUCTURE = {
    "discovery.py:announce": ("discovery.py:_follow",
                              "re-announces the PC over mDNS when its LAN address changes"),
    "onboard.py:code_ticker": ("onboard.py:code_ticker.<locals>.tick",
                               "drops an expired setup code on time, until first-run setup is done"),
    "access.py:setup": ("access.py:kick", "closes the connections of a screen that was just revoked"),
}
INFRASTRUCTURE_TASKS = {task for task, _why in INFRASTRUCTURE.values()}
SPAWNED = "modules.py:spawn.<locals>.run"            # the coroutine of request work started by spawn()


class Stale(Exception):
    """Raised by owned(): the module went off (or off and on again) while the work ran. Callers drop it silently."""


async def owned(app, mid, aw):
    """The one guard for a module's async work: awaits aw for module mid and returns its result. If the module went
    off meanwhile, or off and on again, it raises Stale instead, for a result AND for an error: nothing from an
    earlier on-period is cached, sent or reported. The generation is read when the work starts: aw is a coroutine
    (it begins only here) or a future created just before the call, with no await in between."""
    gen = generation(app, mid)
    try:
        res = await aw
    except Stale:
        raise
    except Exception as e:
        if not still_on(app, mid, gen):
            raise Stale(mid) from e
        raise
    if not still_on(app, mid, gen):
        raise Stale(mid)
    return res


def spawn(app, mid, coro):
    """Starts request-driven work of module mid (a media press and its follow-up reads, a chart, a PC request) as a
    task the module owns: turning the module off cancels it (cancel_work), so nothing it scheduled runs later.
    A Stale result inside it (owned) simply ends it."""
    async def run():
        try:
            return await coro
        except Stale:
            return None
    t = asyncio.ensure_future(run())
    work = app["rt"].setdefault("module_work", {}).setdefault(mid, set())
    work.add(t)
    t.add_done_callback(work.discard)
    return t


def cancel_work(app, mid):
    for t in list(app["rt"].get("module_work", {}).get(mid, ())):
        t.cancel()


def note_states(app):
    """Called by server.sync_modules: bumps the generation of every module whose on/off state changed. Returns the
    ids of the modules that went off."""
    seen, gens, went_off = app["rt"].setdefault("module_on", {}), app["rt"].setdefault("module_gen", {}), []
    for m in REGISTRY:
        on = is_on(app, m.id)
        if seen.get(m.id) != on:
            if seen.get(m.id) and not on:
                went_off.append(m.id)
            seen[m.id] = on
            gens[m.id] = gens.get(m.id, 0) + 1
    return went_off


def owner_of_task(name):
    for m in REGISTRY:
        if name in m.tasks:
            return m
    return None


def owners_of_message(msg_type):
    return [m for m in REGISTRY if msg_type in m.messages]


def message_on(app, msg_type):
    """A message type no module owns (ping, settings, windows...) always passes; else one owner must be on."""
    owners = owners_of_message(msg_type)
    return not owners or any(is_on(app, m.id) for m in owners)


def push_on(app, msg_type):
    """A pushed type no module owns (hello, settings, windows...) always goes out; else one owner must be on."""
    owners = [m for m in REGISTRY if msg_type in m.pushes]
    return not owners or any(is_on(app, m.id) for m in owners)


def hidden(app):
    """Pages and tiles that only modules that are off (or can't run here) own: the screen doesn't show them."""
    on = {m.id for m in REGISTRY if is_on(app, m.id)}
    pages, tiles = set(), set()
    for m in REGISTRY:
        pages.update(m.pages)
        tiles.update(m.tiles)
    for m in REGISTRY:
        if m.id in on:
            pages.difference_update(m.pages)
            tiles.difference_update(m.tiles)
    return {"pages": sorted(pages), "tiles": sorted(tiles)}


def status(app):
    """For the screen (hello): which modules are on, and why one can't run here."""
    return [{"id": m.id, "on": is_on(app, m.id), "supported": support(app, m) is None, "reason": support(app, m) or ""}
            for m in REGISTRY]
