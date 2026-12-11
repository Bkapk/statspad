# SPDX-License-Identifier: AGPL-3.0-or-later
"""W4 tests: the module registry, and that a module that is off does no work (no task, no fetch, no message).
Fake PC, temp data, every feed and loop replaced by a counter: nothing touches the network or real devices.
Run: .venv\\Scripts\\python -m unittest -v tests.test_modules"""
import ast
import asyncio
import collections
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from statspad import access, discovery, feeds, modules, onboard, pairing, server, settings
from tests.helpers import WINDOWS_FEATURES, signed_in

CFG = {"lhm_url": "", "actions": [
    {"id": "lock", "label": "Lock", "group": "System", "icon": "lock", "type": "hotkey", "keys": "win+l"}],
    "location": {"name": "Berlin", "lat": 52.52, "lon": 13.4}, "markets": [{"symbol": "NVDA", "label": "NVIDIA"}],
    "calendar_url": "https://calendar.invalid/basic.ics", "usage": False, "media": False,
    "assistant": {"enabled": False, "actions": []}}
WITH_TASKS = [m for m in modules.REGISTRY if m.tasks]


class Registry(unittest.TestCase):
    def test_manifests_are_complete_and_consistent(self):
        self.assertEqual(len(modules.IDS), len(set(modules.IDS)))
        owners = collections.Counter(t for m in modules.REGISTRY for t in m.tasks)
        self.assertEqual([t for t, n in owners.items() if n > 1], [], "a task belongs to one module")
        for m in modules.REGISTRY:
            self.assertRegex(m.id, r"^[a-z]{2,12}$")
            self.assertTrue(m.name and m.desc, m.id)
            self.assertTrue(set(m.platforms) <= set(modules.PLATFORMS), m.id)
            self.assertTrue(set(m.perms) <= set(pairing.PERMS), m.id)
            self.assertTrue(set(m.pages) <= set(settings.PAGES), m.id)
            self.assertTrue(set(m.tiles) <= set(settings.TILES), m.id)
            for t in m.messages:                 # a screen's message: listed, and its permission is declared
                self.assertIn(t, access.MSG_PERM, (m.id, t))
                self.assertIn(access.MSG_PERM[t], m.perms, (m.id, t))
            for t in m.pushes:                   # a pushed message needs an OUT_PERM entry, or it reaches no one
                self.assertIn(t, access.OUT_PERM, (m.id, t))
            for t in m.tasks:
                self.assertTrue(t in m.run or t in server.TASKS or t in server.FEEDS, (m.id, t))
            json.dumps(m.manifest())
        self.assertEqual(modules.OFF_BY_DEFAULT, {"markets", "uptime", "mcp"})

    def test_platforms_and_reasons(self):
        app = server.make_app(CFG, tempfile.mkdtemp())
        self.assertIsNone(modules.support(app, modules.BY_ID["windows"], "darwin"))
        self.assertIsNone(modules.support(app, modules.BY_ID["uptime"], "darwin"))
        self.assertIsNone(modules.support(app, modules.BY_ID["mcp"], "darwin"))
        self.assertEqual(modules.support(app, modules.BY_ID["windows"], "linux"), "Not on this OS yet")
        self.assertEqual(modules.support(app, modules.BY_ID["media"], "linux"), "Not on this OS yet")
        self.assertIsNone(modules.support(app, modules.BY_ID["weather"], "darwin"))
        self.assertEqual(modules.support(app, modules.BY_ID["assistant"]), "Turned off in config.json")
        self.assertEqual(modules.support(app, modules.BY_ID["media"], "win32"), "Turned off in config.json")


class Work(unittest.IsolatedAsyncioTestCase):
    """Every module's tasks and feeds counted: off means zero calls, on means it runs, off again stops it."""

    async def asyncSetUp(self):
        self.calls = collections.Counter()
        self.patches = [mock.patch.dict(os.environ, {"STATSPAD_FAKE_PC": "1"})]
        for m in modules.REGISTRY:               # every module counts as able to run on this test PC
            self.patches += [mock.patch.object(m, "needs", None), mock.patch.object(m, "platforms", modules.PLATFORMS)]

        def counted(name):
            async def loop(app):
                self.calls[name] += 1
                await asyncio.sleep(3600)
            return loop

        quotes = mock.Mock()
        quotes.quotes.side_effect = lambda mk: self.count("markets", [])
        self.patches += [
            mock.patch.dict(server.TASKS, {n: counted(n) for n in server.TASKS}),
            mock.patch.dict(modules.BY_ID["uptime"].run, {"uptime": counted("uptime")}),
            mock.patch.dict(modules.BY_ID["updates"].run, {"update": counted("update")}),
            mock.patch.object(server, "usage_loop", counted("usage")),
            mock.patch.object(feeds, "fetch_weather", lambda loc: self.count("weather", {"now": {}})),
            mock.patch.object(feeds, "fetch_calendar", lambda url, days: self.count("calendar", {"events": []})),
            mock.patch.object(feeds, "markets_provider", lambda cfg: quotes),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.dir = tempfile.mkdtemp()
        with open(os.path.join(self.dir, "setup.json"), "w") as f:   # an install with every module turned off
            json.dump({"done": True, "modules": {m: False for m in modules.IDS}}, f)
        self.app = server.make_app(CFG, self.dir)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def count(self, name, value):
        self.calls[name] += 1
        return value

    async def turn(self, mid, on):
        await onboard.save_one(self.app, None, "modules", {mid: on})
        await asyncio.sleep(0.2)                 # feeds run their first fetch on a worker thread

    def running(self, m):
        return {t for t in m.tasks if t in self.app["jobs"] and not self.app["jobs"][t].done()}

    async def test_all_off_means_no_work_at_all(self):
        await asyncio.sleep(0.5)
        self.assertEqual(dict(self.calls), {})                          # no loop, no fetch, no quote, no probe
        self.assertEqual({t for m in WITH_TASKS for t in self.running(m)}, set())

    async def test_each_module_starts_and_stops_its_own_work(self):
        for m in WITH_TASKS:
            with self.subTest(module=m.id):
                await self.turn(m.id, True)
                self.assertEqual(self.running(m) | {t for t in m.tasks if self.calls[t]}, set(m.tasks))
                self.assertTrue(all(self.calls[t] >= 1 for t in m.tasks), dict(self.calls))
                others = {t for o in WITH_TASKS if o is not m for t in self.running(o)}
                self.assertEqual(others, set(), "only this module's work runs")
                await self.turn(m.id, False)
                self.assertEqual(self.running(m), set())
                before = dict(self.calls)
                await asyncio.sleep(0.3)
                self.assertEqual(dict(self.calls), before, "nothing more after off")

    async def test_weather_and_markets_off_mean_zero_fetches(self):
        await self.turn("weather", True)
        await self.turn("markets", True)
        self.assertEqual((self.calls["weather"], self.calls["markets"]), (1, 1))
        await self.turn("weather", False)
        await self.turn("markets", False)
        for name in ("weather", "markets"):
            server.restart_job(self.app, name)   # a Settings change (new place, new symbols) restarts feeds...
        await asyncio.sleep(0.3)
        self.assertEqual((self.calls["weather"], self.calls["markets"]), (1, 1))   # ...but not a module that's off
        self.assertNotIn("weather", self.app["state"]["msg"])


class SpeechWarmup(unittest.IsolatedAsyncioTestCase):
    """Loading the PC voice is Statsy's work: not while Statsy is off, once while it is on."""

    async def run_with(self, statsy_on):
        loads, d = [], tempfile.mkdtemp()
        with open(os.path.join(d, "setup.json"), "w") as f:
            json.dump({"done": True, "modules": {m: False for m in modules.IDS}}, f)
        app = server.make_app(dict(CFG, location=None, markets=[]), d)
        with mock.patch.object(server.tts.TTS, "load", lambda self: loads.append(1)), \
                mock.patch.object(modules.BY_ID["assistant"], "needs", None):
            app["onboard"].state.modules["assistant"] = statsy_on
            client = TestClient(TestServer(app))
            await client.start_server()
            await asyncio.sleep(0.5)
            await client.close()
        return loads

    async def test_speech_warmup_follows_statsy(self):
        self.assertEqual(await self.run_with(False), [])
        self.assertEqual(await self.run_with(True), [1])


PKG = os.path.dirname(os.path.abspath(server.__file__)) + os.sep   # statspad's own folder; a checkout folder named
                                                                  # "statspad" (CI) also holds .venv's aiohttp


def is_statspad_code(filename):
    return os.path.abspath(filename).startswith(PKG)


def statspad_tasks():
    """asyncio tasks whose coroutine is statspad code: the background work the server started (request handling
    runs inside aiohttp's own tasks)."""
    out = []
    for t in asyncio.all_tasks():
        code = getattr(t.get_coro(), "cr_code", None)
        if code and is_statspad_code(code.co_filename):
            out.append((code.co_name, t))
    return out


class Created:
    """Every task the event loop creates whose coroutine is statspad code, and every worker-thread call statspad
    makes, recorded as they are created: a task that ends at once is still seen."""

    def __init__(self, loop):
        self.loop, self.tasks, self.executor = loop, [], []
        self.old_factory = loop.get_task_factory()
        loop.set_task_factory(self.factory)
        orig = loop.run_in_executor

        def run_in_executor(ex, fn, *a):
            mod = getattr(fn, "__module__", None) or getattr(getattr(fn, "__self__", None), "__module__", "") or ""
            if mod.startswith("statspad"):
                self.executor.append(getattr(fn, "__qualname__", repr(fn)))
            return orig(ex, fn, *a)
        loop.run_in_executor = run_in_executor

    def factory(self, loop, coro, context=None):
        t = asyncio.Task(coro, loop=loop) if context is None else asyncio.Task(coro, loop=loop, context=context)
        code = getattr(coro, "cr_code", None)
        if code and is_statspad_code(code.co_filename):                # identity: file and qualified name
            self.tasks.append(("%s:%s" % (os.path.basename(code.co_filename), code.co_qualname), t))
        return t

    def close(self):
        self.loop.set_task_factory(self.old_factory)
        del self.loop.run_in_executor


class FakeZeroconf:
    """mDNS without the network: the real discovery.announce path, nothing sent."""
    def __init__(self, *a, **kw):
        self.registered = []

    async def async_register_service(self, info, **kw):
        self.registered.append(info)

    async def async_update_service(self, info):
        pass

    async def async_unregister_service(self, info):
        pass

    async def async_close(self):
        pass


class RealTasks(unittest.IsolatedAsyncioTestCase):
    """The real loops (no counters), the default mDNS path, a connected
    screen and the Clipboard switch on in Settings. Every task the server creates, however short, must belong to a
    module or be infrastructure (modules.INFRASTRUCTURE); with all modules off, only infrastructure runs."""

    async def start(self, modules_on, done=True):
        self.env = mock.patch.dict(os.environ, {"STATSPAD_FAKE_PC": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        zc = mock.patch("zeroconf.asyncio.AsyncZeroconf", FakeZeroconf)
        zc.start()
        self.addCleanup(zc.stop)
        self.created = Created(asyncio.get_running_loop())
        self.addCleanup(self.created.close)
        self.dir = tempfile.mkdtemp()
        with open(os.path.join(self.dir, "setup.json"), "w") as f:
            json.dump({"done": done, "modules": {m: modules_on for m in modules.IDS}}, f)
        with open(os.path.join(self.dir, "settings.json"), "w") as f:
            json.dump({"features": {"clipboard": True}}, f)
        cfg = dict({k: v for k, v in CFG.items() if k != "calendar_url"}, location=None, markets=[])
        self.app = server.make_app(cfg, self.dir)
        self.app["rt"]["port"] = 8790
        self.app.cleanup_ctx.append(discovery.announce)          # as server.main does with "mdns" on (the default)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.ws = await signed_in(self.client)
        await asyncio.sleep(1.5)

    def unowned(self):
        jobs = {id(t) for t in self.app["jobs"].values()}
        return [ident for ident, t in self.created.tasks
                if id(t) not in jobs and ident not in modules.INFRASTRUCTURE_TASKS
                and ident != modules.SPAWNED]                    # modules.spawn: request work a module owns

    async def test_all_off_starts_no_task_at_all(self):
        loads = []
        with mock.patch.object(server.tts.TTS, "load", lambda self: loads.append(1)):
            await self.start(False)
        names = sorted({ident for ident, _t in self.created.tasks})
        self.assertEqual([n for n in names if n not in modules.INFRASTRUCTURE_TASKS], [],
                         "work with every module off")
        self.assertIn("discovery.py:_follow", names, "the mDNS watcher ran (infrastructure)")
        self.assertEqual(self.created.executor, [], "no worker-thread call with every module off")
        self.assertEqual(self.app["jobs"], {})
        self.assertEqual(loads, [], "speech warmup belongs to Statsy")
        await self.ws.close()

    async def test_every_task_the_server_starts_belongs_to_a_module(self):
        await self.start(True)
        self.assertEqual(self.unowned(), [], "tasks outside module control")
        for name in self.app["jobs"]:
            self.assertIsNotNone(modules.owner_of_task(name), name)
        await self.ws.close()

    async def test_a_short_unowned_task_is_caught(self):
        async def blip():                                        # ends before anyone could sample it
            return None
        blip.__code__ = blip.__code__.replace(co_filename=server.__file__, co_qualname="blip")   # as if server.py
        orig = server.sync_modules                                                                # started it

        def sync(app):
            asyncio.ensure_future(blip())
            return orig(app)
        with mock.patch.object(server, "sync_modules", sync):
            await self.start(False)
        self.assertEqual(self.unowned(), ["server.py:blip"])
        await self.ws.close()

    async def test_an_unrelated_task_named_like_infrastructure_is_caught(self):
        async def tick():                                        # same name as the setup ticker
            return None
        tick.__code__ = tick.__code__.replace(co_filename=server.__file__, co_qualname="tick")
        orig = server.sync_modules

        def sync(app):
            asyncio.ensure_future(tick())
            return orig(app)
        with mock.patch.object(server, "sync_modules", sync):
            await self.start(False)
        self.assertEqual(self.unowned(), ["server.py:tick"])
        await self.ws.close()

    async def test_the_setup_ticker_is_infrastructure_until_setup_is_done(self):
        await self.start(False, done=False)
        names = {ident for ident, _t in self.created.tasks}
        self.assertIn("onboard.py:code_ticker.<locals>.tick", names)
        self.assertEqual(self.unowned(), [])
        await self.ws.close()


STATSPAD = os.path.dirname(modules.__file__)
# Every way statspad code can start work that runs on after the call: a task, a future, a worker-thread call, a thread.
STARTS = {"create_task", "ensure_future", "run_in_executor", "run_coroutine_threadsafe", "to_thread", "submit",
          "Thread", "Timer", "start_new_thread"}
WRAPPERS = {"owned", "pc_owned"}           # modules.owned: the result and error are dropped once the module went off
# The other call sites, each with its exact count per kind, and who stops the work. A new site, or one more call at a
# site, fails the guard until it is owned (modules.spawn / modules.owned), or added here with its reason.
ALLOWED = {
    "modules.py:spawn": ({"ensure_future": 1}, "request work of a module, cancelled when it goes off (cancel_work)"),
    "server.py:start_task": ({"ensure_future": 1}, "a module's background job, app['jobs'], stopped when it goes off"),
    "server.py:restart_job": ({"ensure_future": 2}, "a module's feed job, app['jobs'], stopped when it goes off"),
    "server.py:gpu_loop": ({"run_in_executor": 3}, "inside the gpu job (stats), awaited at once"),
    "server.py:poll": ({"run_in_executor": 1}, "inside the weather/markets/calendar feed jobs, awaited at once"),
    "server.py:usage_loop": ({"run_in_executor": 2}, "inside the usage job (assistant), awaited at once"),
    "server.py:battery_loop": ({"run_in_executor": 1}, "inside the battery job, awaited at once"),
    "server.py:tts_warm": ({"run_in_executor": 1}, "inside the tts job (assistant), awaited at once"),
    "server.py:speak_reply": ({"run_in_executor": 1}, "speech on the PC speaker: starts only in Statsy's on-period "
                              "(generation checked before playing); assistant_off stops it (stop_pc)"),
    "server.py:start_geocode": ({"ensure_future": 1}, "the weather place search in Settings: a setup request"),
    "onboard.py:api_macros_test": ({"run_in_executor": 1}, "a macro's steps may wait; awaited at once"),
    "server.py:run_marker": ({"run_in_executor": 1}, "a macro's steps may wait; awaited at once"),
    "server.py:handle": ({"run_in_executor": 1}, "a screen's macro press; steps may wait; awaited at once"),
    "server.py:handle_geocode": ({"run_in_executor": 1}, "the place search itself, awaited at once"),
    "server.py:handle_settings": ({"run_in_executor": 1}, "checks a picked mic exists, awaited at once"),
    "onboard.py:save_one": ({"run_in_executor": 1}, "first-run setup: the autostart switch, awaited at once"),
    "onboard.py:state_body": ({"run_in_executor": 1}, "setup: reads the autostart state (Task Scheduler or "
                              "launchctl) off the event loop, awaited at once"),
    "onboard.py:check_calendar": ({"run_in_executor": 1}, "first-run setup: the calendar link check, awaited"),
    "onboard.py:api_weather_search": ({"run_in_executor": 1}, "first-run setup: the place search, awaited"),
    "app_window.py:api_folder": ({"run_in_executor": 1}, "the app page's Open data folder, awaited at once"),
    "app_window.py:open_in_browser": ({"run_in_executor": 1}, "Open in browser instead, awaited at once"),
    "health.py:one": ({"run_in_executor": 1}, "one Health check, awaited with a timeout; each check bounds its own "
                      "work (netsh: 2 s), so a late one ends by itself"),
    "media.py:Controller.__init__": ({"Thread": 1}, "the media thread; media_off closes it (Controller.close)"),
    "media.py:Controller._submit": ({"run_coroutine_threadsafe": 1}, "a media call on that thread, awaited"),
    "media.py:Controller._start_stop": ({"create_task": 1}, "Controller.close: cancels and awaits what is pending"),
    "remote.py:GlideThread.feed": ({"Thread": 1}, "the trackpad glide; remote_off ends the trackpad"),
    "platform/windows_pc.py:PycawAudio.run": ({"submit": 1}, "the audio COM thread; waits for the result at once (5 s)"),
    "access.py:pair_submit": ({"submit": 1}, "not concurrency: pairing.submit, a pairing request"),
    "shell.py:attach.on_startup": ({"Thread": 2}, "the server's own lifetime under the tray app, not a module: the "
                                   "stdin watcher (the tray's clean stop) and the one-shot hello"),
}


SCHEDULERS = re.compile(r"asyncio|threading|_thread|concurrent|loop|executor|pool", re.I)


def _callee(fn):
    return fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)


def dynamic_start(call):
    """getattr / attrgetter / methodcaller that can reach a start by a name in a string: a start's
    name as a constant, on any target; or any name on asyncio, threading, a loop, an executor or a pool."""
    fn = _callee(call.func)
    if fn == "getattr" and len(call.args) >= 2:
        name = call.args[1]
        if isinstance(name, ast.Constant) and isinstance(name.value, str):
            return name.value in STARTS
        return bool(SCHEDULERS.search(ast.unparse(call.args[0])))
    if fn in ("attrgetter", "methodcaller"):
        return any(not (isinstance(a, ast.Constant) and isinstance(a.value, str)) or
                   a.value.split(".")[-1] in STARTS for a in call.args[:1 if fn == "methodcaller" else None])
    return False


def start_sites(sources):
    """{"file:function": {kind: count}} of every concurrency start in sources ({file name: source text}) that is not
    owned (an argument of owned / pc_owned). Infrastructure sites also check the task they start, by name.
    It sees direct and aliased calls and imports, and getattr/attrgetter/methodcaller by name ("dynamic"); anything
    more dynamic (eval, a name built at runtime on another object) is left to the runtime tracker, RealTasks."""
    found, wrong = {}, []
    for fname, text in sources.items():
        tree = ast.parse(text)
        parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _callee(node.func) in ("getattr", "attrgetter", "methodcaller"):
                if not dynamic_start(node):
                    continue
                kind = "dynamic"
            elif isinstance(node, ast.Attribute):
                kind = node.attr
            elif isinstance(node, ast.Name):
                kind = node.id
            elif isinstance(node, ast.alias):
                kind = node.name.split(".")[-1]
            else:
                continue
            if kind not in STARTS and kind != "dynamic":
                continue
            chain, owned, p, child = [], False, parents.get(node), node
            while p is not None:
                if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    chain.append(p.name)
                if isinstance(p, ast.Call) and child in p.args:
                    fn = p.func
                    if (fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)) in WRAPPERS:
                        owned = True
                p, child = parents.get(p), p
            if owned:
                continue
            site = "%s:%s" % (fname, ".".join(reversed(chain)) or "<module>")
            found.setdefault(site, collections.Counter())[kind] += 1
            infra = modules.INFRASTRUCTURE.get(site)
            if infra:                                           # the right task: kick / _follow / tick
                call = parents.get(node)
                arg = call.args[0] if isinstance(call, ast.Call) and call.args else None
                if isinstance(arg, ast.Lambda):
                    arg = arg.body
                    arg = arg.args[0] if isinstance(arg, ast.Call) and arg.args else arg
                name = getattr(arg.func, "id", None) if isinstance(arg, ast.Call) else None
                if name != infra[0].rsplit(".", 1)[-1].split(":")[-1]:
                    wrong.append(site)
    return {s: dict(c) for s, c in found.items()}, wrong


def statspad_sources():
    out = {}
    for root, _dirs, files in os.walk(STATSPAD):
        for f in files:
            if f.endswith(".py"):
                rel = os.path.relpath(os.path.join(root, f), STATSPAD).replace(os.sep, "/")
                with open(os.path.join(root, f), encoding="utf-8") as fh:
                    out[rel] = fh.read()
    return out


def unexpected(found):
    """Sites the guard rejects: not allowed, a kind or count that differs, or an infrastructure site with more."""
    bad = {}
    for site, kinds in found.items():
        want = ({"ensure_future": 1} if site in modules.INFRASTRUCTURE else ALLOWED.get(site, ({},))[0])
        if kinds != want:
            bad[site] = kinds
    return bad


class StaticGuard(unittest.TestCase):
    """The runtime tracker (RealTasks) only sees what a test run happens to start. This
    reads the source: any task, future, worker-thread call or thread started in statspad/ outside modules.spawn /
    modules.owned, the infrastructure sites and the reviewed list above fails."""

    def test_no_unowned_start_anywhere_in_statspad(self):
        found, wrong = start_sites(statspad_sources())
        self.assertEqual(unexpected(found), {}, "work started outside module control")
        self.assertEqual(wrong, [], "an infrastructure site starts another task")
        self.assertEqual(sorted(s for s in list(ALLOWED) + list(modules.INFRASTRUCTURE) if s not in found), [],
                         "a listed site that no longer exists: drop it from the list")

    def test_injections_fail_it(self):
        src = statspad_sources()

        def bad(name, old, new):
            s = dict(src)
            self.assertIn(old, s[name])
            s[name] = s[name].replace(old, new, 1)
            return unexpected(start_sites(s)[0]) or start_sites(s)[1]
        # an unrelated task named like the setup ticker (the first injection)
        self.assertTrue(bad("server.py", "\nasync def tts_warm(app):",
                            "\nasync def tick():\n    pass\n\n\ndef go():\n    asyncio.ensure_future(tick())\n"
                            "\n\nasync def tts_warm(app):"))
        # a direct create_task in an existing handler (the second)
        self.assertTrue(bad("server.py", "async def handle_pc(app, ws, t, msg):\n",
                            "async def handle_pc(app, ws, t, msg):\n    asyncio.create_task(asyncio.sleep(9))\n"))
        # one more call at a listed site, another kind at a listed site, an aliased import, a thread pool
        self.assertTrue(bad("server.py", "async def battery_loop(app):\n",
                            "async def battery_loop(app):\n    asyncio.ensure_future(asyncio.sleep(9))\n"))
        self.assertTrue(bad("server.py", "def start_geocode(app, ws, msg):\n",
                            "def start_geocode(app, ws, msg):\n    asyncio.get_running_loop().run_in_executor("
                            "None, print)\n"))
        self.assertTrue(bad("server.py", "import asyncio\n", "import asyncio\nfrom asyncio import create_task\n"))
        self.assertTrue(bad("onboard.py", "def save_one(", "def go(pool):\n    pool.submit(print)\n\n\nasync def save_one("))
        # the infrastructure site starting something else, or twice
        self.assertTrue(bad("access.py", "asyncio.ensure_future(kick(app, sid))", "asyncio.ensure_future(go(app, sid))"))
        self.assertTrue(bad("onboard.py", "def code_ticker(", "def code_ticker(*a):\n    asyncio.ensure_future(x())\n"
                            "    asyncio.ensure_future(x())\n\n\ndef old_ticker("))
        # by name in a string: getattr directly and as a call_soon callback, a dynamic name on a
        # loop or an executor, attrgetter and methodcaller
        h = "async def handle_pc(app, ws, t, msg):\n"
        for inj in ('    getattr(asyncio, "create_task")(asyncio.sleep(9))\n',
                    '    asyncio.get_running_loop().call_soon(getattr(asyncio, "create_task"), asyncio.sleep(9))\n',
                    '    getattr(asyncio.get_running_loop(), t)(None, print)\n',
                    '    getattr(app["pc_pool"], "su" + "bmit")(print)\n',
                    '    operator.attrgetter("create_task")(asyncio)(asyncio.sleep(9))\n',
                    '    methodcaller("run_in_executor", None, print)(asyncio.get_running_loop())\n',
                    '    getattr(threading, msg["k"])(target=print).start()\n'):
            self.assertTrue(bad("server.py", h, h + inj), inj)
        # a getattr that reads a plain attribute is fine
        self.assertFalse(bad("server.py", h, h + '    getattr(app.get("remote"), "reason", None)\n'))
        # owned work stays allowed
        self.assertFalse(bad("server.py", "async def handle_pc(app, ws, t, msg):\n",
                             "async def handle_pc(app, ws, t, msg):\n    await modules.owned(app, 'volume', "
                             "asyncio.get_running_loop().run_in_executor(None, print))\n"))


class LateResults(unittest.IsolatedAsyncioTestCase):
    """Work that finishes after its module went off is dropped: no cache, no message."""

    async def test_a_chart_that_arrives_after_markets_went_off_is_dropped(self):
        self.dir = tempfile.mkdtemp()
        with open(os.path.join(self.dir, "setup.json"), "w") as f:
            json.dump({"done": True, "modules": {"markets": True}}, f)
        app = server.make_app(dict(CFG, location=None), self.dir)
        started, release = asyncio.Event(), __import__("threading").Event()
        loop = asyncio.get_running_loop()

        def slow_chart(sym, rng):
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
            return {"range": rng, "points": [1, 2, 3]}
        provider = mock.Mock()
        provider.chart.side_effect = slow_chart
        sent = []
        ws = mock.Mock()
        ws.send_json = mock.AsyncMock(side_effect=lambda m: sent.append(m))
        with mock.patch.object(feeds, "markets_provider", lambda cfg: provider):
            server.sync_modules(app)
            job = asyncio.ensure_future(server.handle_chart(app, ws, {"symbol": "NVDA", "range": "1D"}))
            await asyncio.wait_for(started.wait(), 5)
            await onboard.save_one(app, None, "modules", {"markets": False})   # off while the fetch runs
            self.assertEqual(app["charts"], {})
            release.set()
            await asyncio.wait_for(job, 5)
        self.assertEqual(app["charts"], {}, "no cache refill")
        self.assertEqual(sent, [], "no late chart")
        for t in list(app["jobs"].values()):
            t.cancel()

    async def test_publish_drops_messages_of_a_module_that_is_off(self):
        app = server.make_app(dict(CFG, location=None, markets=[]), tempfile.mkdtemp())   # Markets off by default
        await server.publish(app, {"type": "markets", "items": [{"symbol": "NVDA"}]})
        self.assertNotIn("markets", app["state"]["msg"])
        await server.publish(app, {"type": "weather", "now": {}})                       # Weather on: cached
        self.assertIn("weather", app["state"]["msg"])


class Held:
    """A PC call or provider call held open on its worker thread until release(); then it returns or raises."""

    def __init__(self, loop, result=None, error=None):
        self.loop, self.result, self.error = loop, result, error
        self.started, self.go, self.calls = asyncio.Event(), threading.Event(), 0

    def __call__(self, *a, **kw):
        self.calls += 1
        self.loop.call_soon_threadsafe(self.started.set)
        self.go.wait(5)
        if self.error:
            raise self.error
        return self.result

    def release(self):
        self.go.set()


class Crossing(unittest.IsolatedAsyncioTestCase):
    """A request still running when its module goes off, or off and on again, sends and
    caches nothing afterwards: not its result, not its error (modules.owned)."""

    async def asyncSetUp(self):
        self.env = mock.patch.dict(os.environ, {"STATSPAD_FAKE_PC": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "setup.json"), "w") as f:
            json.dump({"done": True, "modules": {"markets": True}}, f)
        with open(os.path.join(d, "settings.json"), "w") as f:
            json.dump({"features": {"clipboard": True}}, f)
        self.provider = mock.Mock()
        self.provider.quotes.return_value = []
        p = mock.patch.object(feeds, "markets_provider", lambda cfg: self.provider)   # no network
        p.start()
        self.addCleanup(p.stop)
        self.app = server.make_app(dict(CFG, location=None, calendar_url=None), d)
        self.sent = []
        self.ws = mock.Mock(closed=False)
        self.ws.send_json = mock.AsyncMock(side_effect=lambda m: self.sent.append(m))
        server.sync_modules(self.app)
        self.addCleanup(lambda: [t.cancel() for t in self.app["jobs"].values()])

    async def cross(self, mid, coro, held, back_on=True):
        """Runs coro until held is reached, turns mid off (and on again), then lets held finish. The module's own
        loops restart idle, so anything cached afterwards can only come from the old request."""
        async def idle(app):
            await asyncio.sleep(3600)
        job = asyncio.ensure_future(coro)
        await asyncio.wait_for(held.started.wait(), 5)
        with mock.patch.dict(server.TASKS, {t: idle for t in modules.BY_ID[mid].tasks if t in server.TASKS}):
            await onboard.save_one(self.app, None, "modules", {mid: False})
            if back_on:
                await onboard.save_one(self.app, None, "modules", {mid: True})
        held.release()
        await asyncio.wait_for(job, 5)
        await asyncio.sleep(0.1)

    @WINDOWS_FEATURES
    async def test_a_window_list_from_before_does_not_reach_the_new_period(self):
        held = Held(asyncio.get_running_loop(), result=[{"id": 1, "title": "old"}])
        with mock.patch.object(self.app["wins"], "list", held):
            await self.cross("windows", server.handle_pc(self.app, self.ws, "windows", {"type": "windows"}), held)
        self.assertNotIn("windows", self.app["state"]["msg"], "no cache from the old period")
        self.assertEqual(self.sent, [])

    async def test_an_update_check_from_before_does_not_reach_the_new_period(self):
        from statspad import updates

        async def idle(app):
            await asyncio.sleep(3600)
        held = Held(asyncio.get_running_loop(), result={"version": "9.9.9", "notes": "n", "newer": True})
        with mock.patch.dict(modules.BY_ID["updates"].run, {"update": idle}), mock.patch.object(updates, "check", held), \
                mock.patch.object(updates, "installed", lambda: True):
            await onboard.save_one(self.app, None, "modules", {"updates": True})
            await self.cross("updates", server.handle_update(self.app, self.ws, {"type": "update", "op": "check"}),
                             held)
        self.assertNotIn("update", self.app["state"]["msg"], "no cache from the old period")
        self.assertEqual(self.sent, [])
        self.assertIsNone(self.app["updates"].latest, "the old answer isn't kept either")
        self.assertIsNone(self.app["updates"].busy)

    @WINDOWS_FEATURES
    async def test_overlapping_saves_with_a_slow_screen_still_apply_each_off(self):
        # a screen that is slow to receive holds the Settings broadcast of the first save
        gate, got = asyncio.Event(), []

        class SlowScreen:
            closed = False

            async def send_str(self, text):
                got.append(json.loads(text)["type"])
                await gate.wait()

        async def idle(app):
            await asyncio.sleep(3600)
        self.app["clients"].add(SlowScreen())
        held = Held(asyncio.get_running_loop(), result=[{"id": 1, "title": "from before"}])
        with mock.patch.object(access, "may_receive", lambda *a: True), \
                mock.patch.object(self.app["wins"], "list", held), mock.patch.dict(server.TASKS, {"windows": idle}):
            job = asyncio.ensure_future(server.handle_pc(self.app, self.ws, "windows", {"type": "windows"}))
            await asyncio.wait_for(held.started.wait(), 5)
            gen = modules.generation(self.app, "windows")
            off = asyncio.ensure_future(onboard.save_one(self.app, None, "modules", {"windows": False}))
            await asyncio.sleep(0.05)                                   # held in the slow broadcast
            on = asyncio.ensure_future(onboard.save_one(self.app, None, "modules", {"windows": True}))
            await asyncio.sleep(0.05)
            self.assertEqual(modules.generation(self.app, "windows"), gen + 2, "one step per off and per on")
            held.release()
            await asyncio.wait_for(job, 5)
            self.assertNotIn("windows", self.app["state"]["msg"], "the list from before isn't cached")
            self.assertEqual(self.sent, [])
            self.assertNotIn("windows", got, "nor sent")
            gate.set()
            await asyncio.wait_for(asyncio.gather(off, on), 5)
        self.assertTrue(modules.is_on(self.app, "windows"))
        self.assertIn("windows", self.app["jobs"])

    @WINDOWS_FEATURES
    async def test_pc_requests_from_before_are_dropped_result_and_error(self):
        loop = asyncio.get_running_loop()
        for mid, t, target, msg in (("volume", "volume", (self.app["audio"], "set_volume"), {"value": 7}),
                                    ("windows", "focus", (self.app["wins"], "focus"), {"id": 1}),
                                    ("clipboard", "clipboard", (self.app["clip"], "set"), {"text": "x"})):
            for outcome in ({"result": True}, {"error": ValueError("boom")}):
                with self.subTest(module=mid, outcome=list(outcome)):
                    held = Held(loop, **outcome)
                    with mock.patch.object(target[0], target[1], held):
                        await self.cross(mid, server.handle_pc(self.app, self.ws, t, dict(msg, type=t)), held)
                    self.assertEqual(self.sent, [], "no result and no error after the switch")
                    self.assertFalse(set(modules.BY_ID[mid].pushes) & set(self.app["state"]["msg"]))

    async def test_a_chart_failure_from_before_sends_no_error(self):
        loop = asyncio.get_running_loop()
        for back_on in (False, True):
            for outcome in ({"error": OSError("provider down")}, {"result": {"range": "1D", "points": [1]}}):
                with self.subTest(back_on=back_on, outcome=list(outcome)):
                    held = Held(loop, **outcome)
                    self.provider.chart.side_effect = held
                    await self.cross("markets", server.handle_chart(self.app, self.ws, {"symbol": "NVDA", "range": "1D"}),
                                     held, back_on=back_on)
                    self.assertEqual(self.sent, [], "no chart and no error after Markets went off")
                    self.assertEqual(self.app["charts"], {})
                    await onboard.save_one(self.app, None, "modules", {"markets": True})
        self.provider.chart.side_effect = OSError("provider down")          # inside one period: the error comes
        await server.handle_chart(self.app, self.ws, {"symbol": "NVDA", "range": "1D"})
        self.assertEqual(self.sent[-1]["error"], "Couldn't load the chart")

    async def test_media_off_stops_its_follow_up_reads_and_its_thread(self):
        class FakeMedia:
            art, reads, presses, available = None, 0, [], True

            async def read(self):
                FakeMedia.reads += 1
                return {"type": "media", "app": "Player", "status": "paused", "pos": 0, "at": 0}

            async def command(self, op, pos=None):
                FakeMedia.presses.append(op)
                return True

        async def idle(app):
            await asyncio.sleep(3600)
        self.app["media"] = FakeMedia()
        with mock.patch.object(server, "media_loop", idle), \
                mock.patch.object(access, "allows", lambda *a: True), \
                mock.patch.object(modules.BY_ID["media"], "needs", None):         # CFG turns media off
            await onboard.save_one(self.app, None, "modules", {"media": True})
            self.assertTrue(modules.is_on(self.app, "media"))
            ctl = self.app["mctl"]
            await server.handle(self.app, self.ws, {"type": "media", "op": "next"})
            for _ in range(50):                                 # the press runs; its two delayed reads are queued
                if FakeMedia.presses:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.02)
            await onboard.save_one(self.app, None, "modules", {"media": False})
            await asyncio.sleep(1.2)                            # past both delays (0.15 s and 0.8 s)
        self.assertEqual(FakeMedia.presses, ["next"])
        self.assertEqual(FakeMedia.reads, 0, "no reads after Media went off")
        ctl.thread.join(2)
        self.assertFalse(ctl.thread.is_alive(), "the controller thread stopped with Media")
        self.assertNotIn("mctl", self.app)
        self.assertNotIn("media", self.app["state"]["msg"])

    async def test_remote_typing_from_before_sends_nothing(self):
        loop = asyncio.get_running_loop()
        for outcome in ({"result": None}, {"error": OSError("SendInput failed")}):
            with self.subTest(outcome=list(outcome)):
                self.app["remote"].turn_on(self.ws, 2)
                self.app["state"]["msg"].pop("remote", None)
                held = Held(loop, **outcome)
                with mock.patch.object(self.app["remote"], "type", held):
                    await self.cross("remote", server.handle_remote(
                        self.app, self.ws, {"type": "remote", "op": "type", "text": "hi"}), held)
                self.assertEqual(self.sent, [])
                self.assertNotIn("remote", self.app["state"]["msg"])
                self.assertFalse(self.app["remote"].active, "Remote off turns the trackpad off")

    async def test_statsy_requests_from_before_send_nothing(self):
        asst, said = self.app["assistant"], []
        go, started = asyncio.Event(), asyncio.Event()

        async def ask(text, *a, **kw):
            started.set()
            await go.wait()
            return {"role": "assistant", "text": "old answer", "done": []}

        class AsyncHeld:
            def __init__(self):
                self.started = started

            def release(self):
                go.set()

        async def record(app, text):
            said.append(json.loads(text)["type"])
        with mock.patch.object(modules.BY_ID["assistant"], "needs", None), \
                mock.patch.object(access, "allows", lambda *a: True), \
                mock.patch.object(asst, "status", lambda *a: None), mock.patch.object(asst, "ask", ask), \
                mock.patch.object(asst, "cancel") as cancel, mock.patch.object(server, "broadcast", record), \
                mock.patch.object(server, "publish_usage", mock.AsyncMock()):
            await onboard.save_one(self.app, None, "modules", {"assistant": True})
            await self.cross("assistant", server.handle(self.app, self.ws, {"type": "ask", "text": "hi"}), AsyncHeld())
            self.assertEqual([t for t in said if t.startswith("chat")], ["chat_user"], "no reply after Statsy went off")
            cancel.assert_called_once_with()                     # the CLI writing the reply is stopped
            held = Held(asyncio.get_running_loop(), result={"type": "mics", "items": ["Old mic"]})
            with mock.patch.object(server, "mic_list", held):
                await self.cross("assistant", server.handle(self.app, self.ws, {"type": "mics"}), held)
            self.assertEqual(self.sent, [], "no microphone list after Statsy went off")

    async def test_pc_speech_opening_when_statsy_goes_off_never_plays(self):
        # the speaker stream is still being opened on its worker when Statsy goes off
        import types
        import wave
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x00\x01" * 1600)
        opening, release, played, aborted = threading.Event(), threading.Event(), [], []

        class Stream:
            hold = True

            def __init__(self, **kw):
                self.fin = kw["finished_callback"]
                if Stream.hold:
                    opening.set()
                    release.wait(5)                       # held while the PC opens its audio device

            def start(self):
                played.append(1)

            def abort(self):
                aborted.append(1)
                self.fin()

            def close(self):
                pass
        sd = types.SimpleNamespace(OutputStream=Stream, CallbackStop=Exception)

        async def idle(app):
            await asyncio.sleep(3600)
        self.app["settings"].apply({"assistant": {"out": "pc"}})
        with mock.patch.dict(sys.modules, {"sounddevice": sd}), \
                mock.patch.object(modules.BY_ID["assistant"], "needs", None), \
                mock.patch.object(self.app["tts"], "synth", lambda text: (buf.getvalue(), 0.1, "fake", 1)), \
                mock.patch.dict(server.TASKS, {"tts": idle, "usage": idle}), \
                mock.patch.object(server, "usage_loop", idle), mock.patch.object(server, "broadcast", mock.AsyncMock()):
            await onboard.save_one(self.app, None, "modules", {"assistant": True})
            r = await server.speak_reply(self.app, "Hello there", force=True)
            await asyncio.get_running_loop().run_in_executor(None, opening.wait, 5)
            await onboard.save_one(self.app, None, "modules", {"assistant": False})
            await onboard.save_one(self.app, None, "modules", {"assistant": True})      # and on again
            release.set()
            self.assertFalse(await asyncio.wait_for(r["wait"], 5), "reported as not started")
            self.assertEqual(played, [], "no speech after Statsy went off")
            # in one on-period speech still plays, and off stops it while it plays
            Stream.hold = False
            r = await server.speak_reply(self.app, "Hello again", force=True)
            for _ in range(50):
                if played:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(played, [1])
            await onboard.save_one(self.app, None, "modules", {"assistant": False})
            self.assertTrue(await asyncio.wait_for(r["wait"], 5))
            self.assertEqual(aborted, [1], "off stops speech that is playing")

    async def test_statsy_off_mid_transcription_comes_back_idle(self):
        # off while transcribing, then on: idle, and a new recording can start
        import numpy as np
        from statspad import voice
        wav = os.path.join(tempfile.mkdtemp(), "said.wav")
        with open(wav, "wb") as f:
            f.write(voice.to_wav(np.random.default_rng(1).integers(-8000, 8000, voice.RATE * 2).astype("int16").tobytes()))
        v, asked = self.app["voice"], []

        async def idle(app):
            await asyncio.sleep(3600)

        async def ask(app, ws, text, **kw):
            asked.append(text)
        held = Held(asyncio.get_running_loop(), result=("what's the time", "fake", 5))
        with mock.patch.object(modules.BY_ID["assistant"], "needs", None), mock.patch.object(v, "fake_wav", wav), \
                mock.patch.object(v, "status", lambda: None), mock.patch.object(v, "transcribe", held), \
                mock.patch.object(server, "handle_ask", ask), \
                mock.patch.dict(server.TASKS, {"tts": idle, "usage": idle}), \
                mock.patch.object(server, "usage_loop", idle):
            await onboard.save_one(self.app, None, "modules", {"assistant": True})
            self.assertIsNone(v.start())
            job = asyncio.ensure_future(server.voice_stop(self.app))
            await asyncio.wait_for(held.started.wait(), 5)
            self.assertEqual(v.state, "transcribing")
            await onboard.save_one(self.app, None, "modules", {"assistant": False})
            await onboard.save_one(self.app, None, "modules", {"assistant": True})
            self.assertEqual(v.state, "idle")
            self.assertEqual(server.hello(self.app)["voice"]["state"], "idle")
            replay = self.app["state"]["msg"].get("voice_state")              # nothing, or idle: never "transcribing"
            self.assertIn(json.loads(replay)["state"] if replay else "idle", ("idle",))
            self.assertIsNone(v.start(), "a new recording can start")            # not "Already transcribing"
            held.release()
            await asyncio.wait_for(job, 5)
            self.assertEqual(v.state, "listening", "the late transcription doesn't overwrite the new recording")
            self.assertEqual(asked, [])
            self.assertNotIn("voice_text", self.app["state"]["msg"])
            v.cancel()

    def test_every_module_with_requests_is_covered(self):
        # every module a screen can send to is either covered by a crossing test above or does its work at once
        covered = {"volume", "windows", "clipboard", "markets", "media", "remote", "assistant", "updates"}
        at_once = {"todos": "applied to todo.json in the message handler",
                   "macros": "a button runs its allow-listed action in the message handler"}
        with_requests = {m.id for m in modules.REGISTRY if m.messages}
        self.assertEqual(with_requests - covered - set(at_once), set(), "a module with requests nobody checked")
        # that no request starts an unowned task is StaticGuard's job: it reads every call site in statspad/

    async def test_a_request_inside_one_period_still_answers(self):
        await server.handle_pc(self.app, self.ws, "volume", {"type": "volume", "value": 30})
        self.assertEqual(self.sent, [{"type": "result", "action": "volume", "ok": True, "error": None}])
        self.assertIn('"volume":30', self.app["state"]["msg"]["audio"])


class GlideStop(unittest.TestCase):
    """A glide step already taken from the queue, with the input backend still sending
    it, when Remote goes off. No pointer move lands after off returned, and the glide thread ends at once."""

    def test_no_pointer_step_lands_after_remote_off(self):
        from statspad import remote
        entered, release, moves = threading.Event(), threading.Event(), []

        class Backend:
            def move(self, dx, dy):
                if not entered.is_set():
                    entered.set()
                    release.wait(5)                   # the first step is slow to send
                moves.append((dx, dy))
        r = remote.Remote(Backend())
        r.turn_on("screen", 2)
        r.move(400, 0, ms=200)                        # a long glide: many steps
        self.assertTrue(entered.wait(5))
        done = threading.Event()
        off = threading.Thread(target=lambda: (r.turn_off("switch"), done.set()))
        off.start()
        self.assertFalse(done.wait(0.3), "off waits for the step being sent")
        release.set()
        self.assertTrue(done.wait(5))
        landed = len(moves)
        time.sleep(0.3)
        self.assertEqual(len(moves), landed, "no pointer step after off returned")
        self.assertLessEqual(landed, 1)
        r.glide.thread.join(1)
        self.assertFalse(r.glide.thread.is_alive(), "the glide thread ended with off")
        # on again: the trackpad glides as before
        r.turn_on("screen", 2)
        r.move(40, 0, ms=30)
        for _ in range(100):
            if len(moves) > landed:
                break
            time.sleep(0.02)
        self.assertGreater(len(moves), landed)
        r.turn_off("switch")


class MediaStop(unittest.IsolatedAsyncioTestCase):
    """Closing the media controller cancels and awaits what is pending on its loop."""

    async def test_pending_reads_are_cancelled_and_cleaned_up_before_the_thread_ends(self):
        import gc
        from statspad import media
        started, cleaned = threading.Event(), []

        class SlowReader:
            art, available = None, True

            async def read(self):
                started.set()
                try:
                    await asyncio.sleep(3600)
                finally:
                    cleaned.append("read")

        ctl = media.Controller(SlowReader())
        reads = [asyncio.ensure_future(ctl.read()) for _ in range(2)]
        await asyncio.get_running_loop().run_in_executor(None, started.wait, 5)
        with self.assertNoLogs("asyncio", level="ERROR"):
            ctl.close()
            await asyncio.get_running_loop().run_in_executor(None, ctl.thread.join, 5)
            self.assertFalse(ctl.thread.is_alive())
            self.assertEqual(cleaned, ["read", "read"], "each pending read ran its cleanup before the thread ended")
            results = await asyncio.gather(*reads, return_exceptions=True)
            self.assertTrue(all(isinstance(r, asyncio.CancelledError) for r in results), results)
            gc.collect()                           # "Task was destroyed but it is pending!" would be logged here
        ctl.close()                                # closing twice is harmless


class Screen(unittest.IsolatedAsyncioTestCase):
    """What the screen gets: hidden pages and tiles, refused messages, and the example module's tile and data."""

    async def asyncSetUp(self):
        self.env = mock.patch.dict(os.environ, {"STATSPAD_FAKE_PC": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.dir = tempfile.mkdtemp()
        with open(os.path.join(self.dir, "setup.json"), "w") as f:
            json.dump({"done": True, "modules": {"weather": False, "todos": False}}, f)
        cfg = dict({k: v for k, v in CFG.items() if k != "calendar_url"}, location=None, markets=[])  # no fetches
        self.app = server.make_app(cfg, self.dir)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def until(self, ws, typ, cond=lambda m: True):
        for _ in range(80):
            m = await ws.receive_json(timeout=5)
            if m["type"] == typ and cond(m):
                return m
        raise AssertionError("no " + typ)

    async def collect(self, ws, seconds):
        """Every message type that arrives within the given seconds (System may push stats every second)."""
        got, end = [], asyncio.get_running_loop().time() + seconds
        while True:
            left = end - asyncio.get_running_loop().time()
            if left <= 0:
                return got
            try:
                got.append((await ws.receive_json(timeout=left))["type"])
            except asyncio.TimeoutError:
                return got

    async def test_hello_hides_what_modules_that_are_off_own(self):
        ws = await signed_in(self.client)
        h = await self.until(ws, "hello")
        self.assertIn("weather", h["hidden"]["pages"])
        self.assertIn("weather", h["hidden"]["tiles"])
        self.assertIn("markets", h["hidden"]["tiles"])                   # off by default
        self.assertIn("uptime", h["hidden"]["tiles"])
        self.assertNotIn("today", h["hidden"]["pages"])                  # calendar is still on
        self.assertNotIn("weather", h["options"]["tiles"])
        self.assertNotIn("weather", h["options"]["all_pages"])
        self.assertNotIn("weather", [t["id"] for t in h["options"]["home_default"]])
        st = {m["id"]: m for m in h["modules"]}
        self.assertEqual((st["weather"]["on"], st["system"]["on"]), (False, True))
        self.assertEqual(st["media"]["reason"], "Turned off in config.json")
        await ws.close()

    async def test_messages_of_a_module_that_is_off_are_refused(self):
        ws = await signed_in(self.client)
        await ws.send_json({"type": "todo", "op": "add", "text": "milk"})            # To-dos off
        m = await self.until(ws, "result", lambda m: m["action"] == "todo")
        self.assertEqual((m["ok"], m["error"]), (False, "module off"))
        await ws.send_json({"type": "chart", "symbol": "NVDA", "range": "1d"})       # Markets off by default
        m = await self.until(ws, "result", lambda m: m["action"] == "chart")
        self.assertEqual(m["error"], "module off")
        await onboard.save_one(self.app, None, "modules", {"todos": True})
        await ws.send_json({"type": "todo", "op": "add", "text": "milk"})
        m = await self.until(ws, "todo")
        self.assertIn("milk", json.dumps(m))
        await ws.close()

    @WINDOWS_FEATURES
    async def test_a_screen_that_connects_later_gets_nothing_from_a_module_that_is_off(self):
        ws = await signed_in(self.client)
        await self.until(ws, "stats")                                     # System is on: stats every second
        await ws.close()
        await onboard.save_one(self.app, None, "modules", {"system": False})
        self.assertNotIn("stats", self.app["jobs"])
        self.assertNotIn("stats", self.app["state"]["msg"])               # no stale replay
        late = await signed_in(self.client)
        got = []
        try:
            while True:
                got.append((await late.receive_json(timeout=2.5))["type"])
        except asyncio.TimeoutError:
            pass
        self.assertIn("hello", got)
        self.assertNotIn("stats", got)
        await late.close()

    async def test_connect_replay_goes_through_the_module_gate(self):
        # To-dos off and Statsy off (disabled in the config): a new screen gets neither its to-do
        # list nor the chat history, even with every permission
        self.app["assistant"].history = [{"role": "user", "text": "a private question"}]
        ws = await signed_in(self.client)
        got = await self.collect(ws, 2.0)
        self.assertIn("hello", got)
        self.assertNotIn("todo", got)
        self.assertNotIn("chat_history", got)
        await ws.close()
        await onboard.save_one(self.app, None, "modules", {"todos": True})
        ws = await signed_in(self.client)
        await self.until(ws, "todo")                                      # on again: it comes
        await ws.close()

    @WINDOWS_FEATURES
    async def test_statsy_markers_respect_the_modules(self):
        # [[run:ID]] needs Macros on, [[todo:...]] needs To-dos on
        pressed = []
        self.app["assistant"].allowed = ["lock"]
        with mock.patch.object(server, "LOCK", lambda: pressed.append(1)):
            await onboard.save_one(self.app, None, "modules", {"macros": False})
            r = await server.run_marker(self.app, "run", "lock")
            self.assertEqual((r["ok"], r["error"], pressed), (False, "module off", []))
            r = await server.run_marker(self.app, "todo", "buy milk")      # To-dos is off in this install
            self.assertEqual((r["ok"], r["error"]), (False, "module off"))
            self.assertNotIn("buy milk", json.dumps(self.app["todo"].view()))
            await onboard.save_one(self.app, None, "modules", {"macros": True, "todos": True})
            self.assertTrue((await server.run_marker(self.app, "run", "lock"))["ok"])
            self.assertTrue((await server.run_marker(self.app, "todo", "buy milk"))["ok"])
        self.assertEqual(pressed, [1])
        self.assertIn("buy milk", json.dumps(self.app["todo"].view()))

    async def test_the_example_module_adds_its_tile_and_its_data(self):
        ws = await signed_in(self.client)
        await self.until(ws, "hello")
        await onboard.save_one(self.app, None, "modules", {"uptime": True})
        h = await self.until(ws, "hello")                                 # every screen learns what changed
        self.assertNotIn("uptime", h["hidden"]["tiles"])
        self.assertIn({"id": "uptime", "w": 1, "h": 1, "size": "small"}, self.app["settings"].get("home"))
        m = await self.until(ws, "uptime")
        self.assertGreater(m["up"], 0)
        await onboard.save_one(self.app, None, "modules", {"uptime": False})
        self.assertNotIn("uptime", self.app["jobs"])
        self.assertNotIn({"id": "uptime", "w": 1, "h": 1, "size": "small"}, self.app["settings"].get("home"))
        await ws.close()


if __name__ == "__main__":
    unittest.main()
