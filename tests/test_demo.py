# SPDX-License-Identifier: AGPL-3.0-or-later
"""W7: `statspad demo` (statspad/demo.py). Every module shows made-up data; nothing reaches the network, no real PC
data shows, no button reaches the PC, and this PC's browser needs no pairing.
Run: .venv\\Scripts\\python -m unittest -v tests.test_demo"""
import asyncio
import contextlib
import io
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from statspad import access, demo, feeds, modules, onboard, pairing, providers, server
from tests.helpers import WINDOWS_FEATURES

# what every module that can run here pushes in the demo
WANT = {"system": "stats", "media": "media", "volume": "audio", "weather": "weather", "calendar": "calendar",
        "todos": "todo", "markets": "markets", "assistant": "usage", "remote": "remote", "battery": "battery",
        "windows": "windows", "uptime": "uptime"}


class Demo(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.real = {socket.gethostname()} | {ip for ip in access.lan_ipv4() if not ip.startswith("127.")}
        self.enterContext(mock.patch.dict(os.environ, {"STATSPAD_FAKE_PC": "1"}))
        self.enterContext(demo.isolated())
        self.data = Path(tempfile.mkdtemp())
        demo.prepare(self.data)
        self.app = server.make_app(demo.config(), self.data, cfg_path=self.data / "config.json")
        with contextlib.redirect_stdout(io.StringIO()):
            self.key, self.sid = demo.install(self.app)
        self.c = TestClient(TestServer(self.app, host="127.0.0.1"))
        await self.c.start_server()
        self.addAsyncCleanup(self.c.close)

    async def signed_in(self):
        ws = await self.c.ws_connect("/ws")
        ch = await ws.receive_json(timeout=5)
        await ws.send_json({"type": "auth", "sid": self.sid, "mac": pairing.hmac_hex(self.key, "auth|" + ch["n"])})
        ok = await ws.receive_json(timeout=5)
        self.assertTrue(ok.get("ok"), ok)
        return ws

    async def collect(self, ws, want, wait=8):
        seen, texts = {}, []
        loop = asyncio.get_running_loop()
        end = loop.time() + wait
        while set(want) - set(seen) and loop.time() < end:
            try:
                m = await ws.receive(timeout=max(0.1, end - loop.time()))
            except asyncio.TimeoutError:
                break
            if m.type.name != "TEXT":
                break
            texts.append(m.data)
            d = json.loads(m.data)
            seen.setdefault(d.get("type"), d)
        return seen, texts

    async def test_the_app_page_opens_on_this_pc_with_made_up_devices_and_health(self):
        """`statspad demo --app`: /app hands this PC's browser a local session (as the tray window's token would);
        Devices shows the demo's screens, one connected; Health has every row; Open folder only prints."""
        r = await self.c.get("/app", allow_redirects=False)
        self.assertEqual(r.status, 302)
        self.assertEqual(r.headers["Location"], "/app?demo=1#owner=" + self.app["owner_token"])
        self.assertNotIn("Set-Cookie", r.headers)                       # never a cookie
        self.assertEqual((await self.c.get("/app?demo=1")).status, 200)
        s = await (await self.c.post("/app/api/session", headers={"X-Statspad-Owner": self.app["owner_token"],
                                                                  "X-Statspad-Setup": "1"})).json()
        self.c.session._default_headers[onboard.SESSION_HEADER] = s["session"]
        d = await (await self.c.get("/app/api/devices")).json()
        self.assertEqual(sorted(s["name"] for s in d["devices"]), sorted([demo.SCREEN, demo.OTHER_SCREEN]))
        self.assertEqual(d["online"], 1)
        self.assertEqual([s["owner"] for s in d["devices"] if s["name"] == demo.SCREEN], [True])
        h = await (await self.c.get("/app/api/health")).json()
        self.assertEqual(len(h["checks"]), 3 + len(modules.IDS))      # the PC's own rows, then one per module
        self.assertEqual({c["id"]: c["status"] for c in h["checks"]}["discovery"], "ok")
        from statspad.platform import demo as demo_platform
        with contextlib.redirect_stdout(io.StringIO()):
            r = await self.c.post("/app/api/folder", json={}, headers={"X-Statspad-Setup": "1"})
        self.assertEqual(r.status, 200)
        self.assertEqual(demo_platform.CALLS[-1], "show the data folder")
        o = await (await self.c.get("/app/api/overview")).json()
        self.assertTrue(o["demo"])
        # never for the network: the demo's door is loopback only
        r = await self.c.get("/app", headers={"Host": "192.168.1.2:8780"})
        self.assertEqual(r.status, 403)

    @WINDOWS_FEATURES
    async def test_every_module_shows_made_up_data(self):
        on = [m for m, t in WANT.items() if modules.support(self.app, modules.BY_ID[m]) is None]
        for m in on:
            self.assertTrue(modules.is_on(self.app, m), m)
        ws = await self.signed_in()
        seen, texts = await self.collect(ws, ["hello"] + [WANT[m] for m in on])
        self.assertEqual(sorted(set(WANT[m] for m in on) - set(seen)), [])
        self.assertEqual(seen["hello"]["host"], demo.DEMO_NAME)
        self.assertEqual(seen["stats"]["gpu"]["name"], "Demo GPU")
        self.assertEqual(seen["weather"]["name"], "Demo City")
        self.assertTrue(seen["calendar"]["set"])
        self.assertEqual([i["text"] for i in seen["todo"]["items"]], [t for t, _ in demo.TODOS])
        self.assertEqual([q["symbol"] for q in seen["markets"]["items"]], [m["symbol"] for m in demo.MARKETS])
        self.assertEqual(seen["usage"]["claude"]["session"]["pct"], 42.0)
        if "media" in seen:
            self.assertEqual(seen["media"]["title"], demo.TRACKS[0][0])
        # nothing about this PC: its name and its addresses never appear
        for t in texts:
            for r in self.real:
                self.assertNotIn(r, t)
        # a chart, Statsy and a button press: all made up, nothing runs on the PC
        await ws.send_json({"type": "chart", "symbol": "NVDA", "range": "1M"})
        await ws.send_json({"type": "ask", "text": "How is my PC?"})
        await ws.send_json({"action": "lock"})
        got, _t = await self.collect(ws, ["chart", "chat_done", "result"], wait=10)
        self.assertEqual(len(got["chart"]["points"]), 22)
        self.assertIsNone(got["chat_done"]["entry"]["error"])
        self.assertIn("demo", got["chat_done"]["entry"]["text"])
        self.assertEqual((got["result"]["action"], got["result"]["ok"]), ("lock", True))
        await ws.close()

    async def test_nothing_leaves_the_pc(self):
        for name in ("api.open-meteo.com", "query1.finance.yahoo.com", "api.openai.com", "example.com"):
            with self.assertRaises(demo.NoNetwork):
                socket.getaddrinfo(name, 443)
        self.assertTrue(socket.getaddrinfo("127.0.0.1", 80))
        import aiohttp
        async with aiohttp.ClientSession() as s:                       # the providers' and feeds' HTTP client too
            with self.assertRaises(aiohttp.ClientConnectorError):
                await s.get("https://api.anthropic.com/v1/messages")
        with self.assertRaises(OSError):
            feeds.fetch_weather({"name": "x", "lat": 1, "lon": 2})       # the real feed can't reach anything
        self.assertEqual(providers.HTTP["ollama"].name, "Demo answers")
        self.assertEqual(feeds.markets_provider(self.app["cfg"]).name, "demo")
        self.assertEqual(access.lan_ipv4(), [demo.DEMO_IP])
        sec = self.app["pairing"].secrets                              # a keychain in memory, never the OS one
        self.assertIsInstance(sec.keyring, demo.MemoryKeychain)
        sec.put("calendar_url", "https://example.invalid/demo.ics")
        self.assertEqual(sec.keyring.items[(pairing.KEYRING_SERVICE, "calendar_url@" + sec.account)],
                         "https://example.invalid/demo.ics")
        for a in self.app["actions"].values():                         # every button only prints
            with contextlib.redirect_stdout(io.StringIO()) as out:
                a["run"]()
            self.assertIn("nothing runs in the demo", out.getvalue())

    @WINDOWS_FEATURES
    async def test_where_buttons_run_the_demo_only_logs(self):
        """Second lock: even if a button's run were real, a press from a screen or from Statsy only
        logs while app["demo"] is set. Unknown ids are still refused."""
        self.assertTrue(self.app["demo"])
        ran = []
        for a in self.app["actions"].values():
            a["run"] = (lambda aid: lambda: ran.append(aid))(a["id"])
        ws = await self.signed_in()
        await self.collect(ws, ["hello"])
        for aid in list(self.app["actions"]) + ["no_such_button"]:
            with contextlib.redirect_stdout(io.StringIO()):
                await ws.send_json({"action": aid})
                got, _t = await self.collect(ws, ["result"])
            self.assertEqual(got["result"]["ok"], aid != "no_such_button", aid)
        await ws.close()
        aid = next(iter(self.app["actions"]))
        self.app["assistant"].allowed = [aid]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            r = await server.run_marker(self.app, "run", aid)
        self.assertTrue(r["ok"])
        self.assertIn("nothing runs in the demo", out.getvalue())
        self.assertEqual(ran, [])

    async def test_this_pcs_browser_needs_no_pairing(self):
        r = await self.c.get("/?page=weather", allow_redirects=False)
        self.assertEqual(r.status, 302)
        loc = r.headers["Location"]
        self.assertTrue(loc.startswith("/?page=weather&demo=1#k="), loc)
        self.assertIn("&i=" + self.sid, loc)
        self.assertNotIn(self.key, loc.split("#")[0])                  # the key only in the fragment
        r = await self.c.get("/?demo=1", allow_redirects=False)
        self.assertEqual(r.status, 200)
        h = await (await self.c.get("/hello")).json()
        self.assertEqual((h["name"], h["host"], h["ips"]), (demo.DEMO_NAME, demo.DEMO_HOST + ".local", [demo.DEMO_IP]))


class SetupMode(unittest.IsolatedAsyncioTestCase):
    """`statspad demo --setup`: the first-run setup page on this PC, with the demo's stand-ins."""

    async def test_the_setup_page_shows_only_made_up_facts(self):
        self.enterContext(mock.patch.dict(os.environ, {"STATSPAD_FAKE_PC": "1"}))
        self.enterContext(demo.isolated())
        data = Path(tempfile.mkdtemp())
        demo.prepare(data, setup_done=False)
        app = server.make_app(demo.config(), data, cfg_path=data / "config.json")
        with contextlib.redirect_stdout(io.StringIO()):
            demo.install(app)
        c = TestClient(TestServer(app, host="127.0.0.1"))
        await c.start_server()
        self.addAsyncCleanup(c.close)
        r = await c.get("/", allow_redirects=False)
        self.assertEqual((r.status, r.headers["Location"]), (302, "/setup"))      # no demo key before setup
        st = await (await c.get("/setup/api/state")).json()
        self.assertTrue(st["is_local"])
        self.assertEqual(st["host"]["name"], demo.DEMO_NAME)
        self.assertEqual(st["host"]["lan_url"], "http://%s:%d/" % (demo.DEMO_IP, c.port))  # its real port
        self.assertEqual(st["host"]["port_outside"], not 8790 <= c.port <= 8799)      # the note agrees with it
        self.assertEqual(st["host"]["hostname"], demo.DEMO_HOST + ".local")
        self.assertEqual(st["assistant"]["detected"], {"ollama": {"found": True, "models": ["demo"]},
                                                       "cli": [{"id": "claude", "name": "Claude Code", "found": False},
                                                               {"id": "codex", "name": "Codex", "found": False}]})
        self.assertTrue(st["keychain"])                     # the demo's in-memory keychain: setup can save links
        found = await (await c.get("/setup/api/weather/search?q=Berlin")).json()
        self.assertEqual([f["name"] for f in found], [p["name"] for p in demo.PLACES])


REAL_FEATURES = ("press", "lock", "launch", "autostart", "audio_backend", "windows_backend", "clipboard_backend",
                 "input_backend", "media_backend", "speech_engine", "gpu_sources", "boost_thread")


class Sealed(unittest.IsolatedAsyncioTestCase):
    """The demo is sealed at the OS seam. Every real adapter (windows, macos, other)
    and subprocess.Popen are replaced by sentinels that record and raise; STATSPAD_FAKE_PC is unset, so only the
    demo's adapter stands between a button and the PC. Every button type, volume, the trackpad, the windows list,
    clipboard, Now Playing, autostart, voices, the GPU and the keychain are checked before and after setup saves the
    buttons and after modules are turned off and on again."""

    async def asyncSetUp(self):
        from statspad import onboard
        from statspad.platform import demo as demo_pc, macos, other, windows
        self.hits = []

        def sentinel(where):
            def hit(*a, **k):
                self.hits.append(where)
                raise AssertionError("demo reached the real %s" % where)
            return hit
        for mod in (windows, macos, other):
            for n in REAL_FEATURES:
                self.enterContext(mock.patch.object(mod, n, sentinel("%s.%s" % (mod.__name__, n))))
        self.enterContext(mock.patch("subprocess.Popen", sentinel("subprocess.Popen")))
        env = dict(os.environ)
        env.pop("STATSPAD_FAKE_PC", None)
        self.enterContext(mock.patch.dict(os.environ, env, clear=True))
        self.enterContext(mock.patch.object(modules.BY_ID["macros"], "platforms", modules.PLATFORMS))
        self.enterContext(demo.isolated())
        self.calls = demo_pc.CALLS
        self.data = Path(tempfile.mkdtemp())
        demo.prepare(self.data, setup_done=False)                   # `statspad demo --setup`
        self.app = server.make_app(demo.config(), self.data, cfg_path=self.data / "config.json")
        with contextlib.redirect_stdout(io.StringIO()):
            demo.install(self.app)
        self.c = TestClient(TestServer(self.app, host="127.0.0.1"))
        await self.c.start_server()
        self.addAsyncCleanup(self.c.close)
        self.onboard = onboard

    async def save(self, body):
        r = await self.c.post("/setup/api/save", json=body, headers={"X-Statspad-Setup": "1"})
        self.assertEqual(r.status, 200, await r.text())

    def exercise(self, when):
        from statspad import pc, platform, remote
        from statspad.platform import demo as demo_pc
        app = self.app
        types = {a.get("type") for a in app["cfg"]["actions"]}
        self.assertTrue({"lock", "hotkey", "media", "volume", "launch"} <= types, (when, types))
        n = len(self.calls)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            for aid in app["actions"]:
                app["actions"][aid]["run"]()
            app["audio"].set_volume(30)
            app["remote"].b.type("hello")
            ob = app["onboard"].autostart
            self.assertTrue(ob.set(True).is_ok, when)
        self.assertEqual(len(self.calls) - n, len(app["actions"]) + 1, (when, self.calls[n:]))  # + autostart
        self.assertIn("Lock PC", self.calls[n:], when)
        self.assertIn("nothing runs in the demo", out.getvalue())
        self.assertIs(platform.features(), demo_pc, when)
        self.assertIs(platform.features("win32"), demo_pc, when)
        self.assertIs(platform.features("darwin"), demo_pc, when)
        with self.assertRaises(platform.Unsupported):
            platform.current()
        self.assertIsInstance(app["audio"].b, pc.FakeAudio, when)
        self.assertIsInstance(app["wins"].b, pc.FakeWindows, when)
        self.assertIsInstance(app["clip"].b, pc.FakeClipboard, when)
        self.assertIsInstance(app["remote"].b, remote.FakeInput, when)
        self.assertIsInstance(app["media"], demo.Media, when)
        self.assertIsInstance(app["pairing"].secrets.keyring, demo.MemoryKeychain, when)
        self.assertFalse(app["voice"].enabled or app["tts"].enabled, when)          # no mic, no PC voice
        with self.assertRaisesRegex(OSError, "demo"):
            platform.features().speech_engine()
        self.assertEqual(platform.features().gpu_sources(), (), when)
        self.assertEqual(self.hits, [], when)

    @WINDOWS_FEATURES
    async def test_no_action_reaches_the_pc_before_or_after_setup_and_module_changes(self):
        self.exercise("at start")
        await self.save({"macros": list(self.onboard.TEMPLATE_IDS)})        # rebuilds every button
        self.assertTrue(set(self.onboard.TEMPLATE_IDS) <= set(self.app["actions"]))   # + the example's own
        self.exercise("after setup saved the buttons")
        off = {m: False for m in ("macros", "volume", "media", "remote", "windows", "clipboard", "battery")}
        await self.save({"modules": off})
        await self.save({"modules": {m: True for m in off}})
        self.exercise("after modules went off and on")
        await self.save({"autostart": False})
        self.assertEqual(self.hits, [])


class NoRealAdapterImports(unittest.TestCase):
    """The demo and its adapter never import a real one: a static check of both files, plus the factory's demo
    branch returning before any import."""

    def test_demo_files_import_no_real_platform_module(self):
        import ast
        import statspad
        root = Path(statspad.__file__).parent
        banned = {"windows", "windows_input", "windows_media", "windows_pc", "windows_tts", "macos", "other",
                  "ctypes", "subprocess", "keyring", "sounddevice", "winreg", "hid"}
        for f in (root / "demo.py", root / "platform" / "demo.py"):
            for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""] + [a.name for a in node.names]
                for n in names:
                    self.assertNotIn(n.split(".")[-1], banned, "%s imports %s" % (f.name, n))
        src = (root / "platform" / "__init__.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "features")
        first = fn.body[1] if isinstance(fn.body[0], ast.Expr) else fn.body[0]       # after the docstring
        self.assertIsInstance(first, ast.If)
        self.assertIn("_demo", ast.unparse(first.test))
        self.assertIsInstance(first.body[0], ast.Return)

    def test_a_demo_process_never_loads_a_real_adapter(self):
        """In a fresh interpreter: the demo built, every button pressed, setup's button save done; afterwards no
        real adapter module has even been imported."""
        import subprocess
        import sys
        code = r"""
import asyncio, contextlib, io, json, os, sys, tempfile
from pathlib import Path
os.environ.pop("STATSPAD_FAKE_PC", None)
from statspad import demo, modules, onboard, server
modules.BY_ID["macros"].platforms = modules.PLATFORMS
d = Path(tempfile.mkdtemp())
with demo.isolated(), contextlib.redirect_stdout(io.StringIO()):
    demo.prepare(d, setup_done=False)
    app = server.make_app(demo.config(), d, cfg_path=d / "config.json")
    demo.install(app)
    for a in app["actions"].values():
        a["run"]()
    async def go():
        await onboard.save_one(app, None, "macros", list(onboard.TEMPLATE_IDS))
    asyncio.run(go())
    for a in app["actions"].values():
        a["run"]()
real = sorted(m for m in sys.modules if m.startswith("statspad.platform.") and m != "statspad.platform.demo")
print(json.dumps(real))
"""
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                           cwd=str(Path(__file__).resolve().parents[1]))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1]), [])


class Isolation(unittest.TestCase):
    def test_the_stand_ins_are_undone(self):
        before = (socket.getaddrinfo, access.lan_ipv4, feeds.geocode, providers.HTTP["ollama"], server.mic_list)
        with demo.isolated():
            self.assertIsNot(socket.getaddrinfo, before[0])
        self.assertEqual((socket.getaddrinfo, access.lan_ipv4, feeds.geocode, providers.HTTP["ollama"],
                          server.mic_list), before)
        self.assertNotIn("demo", feeds.MARKET_PROVIDERS)

    def test_setup_mode_starts_at_first_run(self):
        d = Path(tempfile.mkdtemp())
        demo.prepare(d, setup_done=False)
        self.assertFalse((d / "setup.json").exists())
        self.assertEqual(json.loads((d / "pairing.json").read_text())["device"]["name"], demo.DEMO_NAME)

