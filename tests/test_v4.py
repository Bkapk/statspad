# SPDX-License-Identifier: AGPL-3.0-or-later
"""v2.3 tests: Home bento layout validation, audio-output and window allowlists, volume, clipboard,
screen route removed (v2.5), window icons, the usage refresh rate limit, plan name and per-model usage rows.
Everything runs on the STATSPAD_FAKE_PC stand-ins: no real audio device, window, clipboard is touched.
Run: .venv\\Scripts\\python -m unittest -v tests.test_v4"""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from statspad import feeds
from statspad import modules
from statspad import pc
from statspad import server
from statspad import settings
from tests.helpers import WINDOWS_FEATURES, signed_in

CFG = {"lhm_url": "", "actions": [
    {"id": "lock", "label": "Lock", "group": "System", "icon": "lock", "type": "hotkey", "keys": "win+l"}],
    "location": None, "markets": [], "usage": False, "media": False,
    "assistant": {"enabled": False, "actions": []}}


class Bento(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = Path(self.dir) / "settings.json"

    def test_default_layout_is_valid_and_complete(self):
        d = settings.defaults({})
        self.assertEqual(settings._home(d["home"]), d["home"])
        own = {t for m in modules.REGISTRY for t in m.tile_sizes}      # a module's own tile joins when it's on
        self.assertEqual({t["id"] for t in d["home"]}, set(settings.TILES) - own)
        self.assertEqual(d["features"], {"clipboard": False})
        self.assertEqual(d["pages"][:2], ["home", "system"])

    def test_layout_saved_reordered_resized_hidden(self):
        s = settings.Settings({}, self.path)
        lay = [{"id": "today", "size": "medium"}, {"id": "media", "size": "medium"}, {"id": "lock", "size": "small"}]
        changed, err = s.apply({"home": lay})
        self.assertIsNone(err)
        self.assertEqual(changed, ["home"])
        cells = [{"id": "today", "w": 2, "h": 1, "size": "medium"}, {"id": "media", "w": 2, "h": 1, "size": "medium"},
                 {"id": "lock", "w": 1, "h": 1, "size": "small"}]                 # an old {id, size} list, in cells
        self.assertEqual(s.get("home"), cells)
        self.assertEqual(settings.Settings({}, self.path).get("home"), cells)  # survives a restart
        changed, err = s.apply({"home": []})  # every tile hidden is allowed
        self.assertIsNone(err)

    def test_bad_layouts_rejected_and_not_saved(self):
        s = settings.Settings({}, self.path)
        bad = [{"home": "media"}, {"home": [{"id": "shell", "size": "small"}]},
               {"home": [{"id": "media", "size": "large"}, {"id": "media", "size": "medium"}]},
               {"home": [{"id": "lock", "size": "large"}]}, {"home": [{"id": "media", "size": "huge"}]},
               {"home": [{"id": "media", "size": "large", "cmd": "calc"}]}, {"home": [{"id": "media"}]},
               {"home": [["media", "large"]]}, {"home": [{"id": "media", "size": "large"}] * 13},
               {"features": {"clipboard": "yes"}}, {"features": {"keylogger": True}}, {"features": []}]
        for p in bad:
            changed, err = s.apply(p)
            self.assertIsNone(changed, p)
            self.assertTrue(err, p)
        self.assertFalse(self.path.exists())


class Allowlists(unittest.TestCase):
    def test_audio_output_only_from_fresh_enumeration(self):
        fake = pc.FakeAudio()
        a = pc.Audio(fake)
        for bad in ("{0.0.0.00000000}.{not-listed}", "", None, 5, ["x"], "x" * 500, "Speakers (Studio Monitors)"):
            with self.assertRaises(ValueError):
                a.set_default(bad)
        self.assertEqual(fake.calls, [])  # nothing reached the device layer
        outs = a.set_default("{0.0.0.00000000}.{fake-2}")
        self.assertEqual(fake.calls, [("default", "{0.0.0.00000000}.{fake-2}")])
        self.assertEqual([o["id"] for o in outs if o["default"]], ["{0.0.0.00000000}.{fake-2}"])
        # a device that was listed before but is gone now (unplugged) is refused
        gone = fake.devs.pop(2)["id"]
        with self.assertRaises(ValueError):
            a.set_default(gone)

    def test_window_focus_only_from_fresh_enumeration(self):
        fake = pc.FakeWindows()
        w = pc.Windows(fake)
        listed = w.list()
        self.assertNotIn("exe", listed[0])  # only id/title/app/active/min leave the PC
        for bad in (9999, "1001", 1001.0, True, None, -1):
            with self.assertRaises(ValueError):
                w.focus(bad)
        fake.items = [x for x in fake.items if x["id"] != 1002]  # window closed since the iPad's list
        with self.assertRaises(ValueError):
            w.focus(1002)
        self.assertEqual(fake.calls, [])
        self.assertTrue(w.focus(1004))
        self.assertEqual(fake.calls, [("focus", 1004)])
        with self.assertRaises(ValueError):
            w.icon(424242)

    def test_volume_and_clipboard_rules(self):
        for good, want in ((0, 0), (100, 100), (37.4, 37), (55.6, 56)):
            self.assertEqual(pc.clamp_volume(good), want)
        for bad in (-1, 101, "50", True, None, float("nan"), [50]):
            with self.assertRaises(ValueError):
                pc.clamp_volume(bad)
        fake = pc.FakeAudio()
        a = pc.Audio(fake)
        self.assertEqual(a.set_volume(40)["volume"], 40)
        with self.assertRaises(ValueError):
            a.set_mute("yes")
        self.assertEqual(fake.calls, [("volume", 40)])
        self.assertEqual(pc.clean_clip("héllo ë ç"), "héllo ë ç")
        for bad in ("", "a\x00b", "x" * (pc.CLIP_MAX + 1), 5, None):
            with self.assertRaises(ValueError):
                pc.clean_clip(bad)


class Usage(unittest.TestCase):
    def test_plan_and_model_rows(self):
        ev = {"rate_limit_info": {"unifiedWindows": {
            "five_hour": {"utilization": 0.43, "resetsAt": 1}, "seven_day": {"utilization": 0.29, "resetsAt": 2},
            "seven_day_opus": {"utilization": 0.15, "resetsAt": 2}}}}
        u = feeds.claude_usage_from_event(ev, now=10)
        self.assertEqual(u["session"]["pct"], 43.0)
        self.assertEqual(u["models"], [{"name": "Opus", "pct": 15.0, "resets": 2}])
        ev["rate_limit_info"]["unifiedWindows"].pop("seven_day_opus")
        self.assertNotIn("models", feeds.claude_usage_from_event(ev))  # no invented rows
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(feeds.claude_plan(d))
            Path(d, ".claude.json").write_text(json.dumps({"oauthAccount": {"organizationType": "claude_max",
                                                                             "emailAddress": "x"}}))
            self.assertEqual(feeds.claude_plan(d), "Max")

    def test_plan_honours_claude_config_dir(self):
        def put(d, org):
            Path(d, ".claude.json").write_text(json.dumps({"oauthAccount": {"organizationType": org}}))
        with tempfile.TemporaryDirectory() as cfg, tempfile.TemporaryDirectory() as home:
            with mock.patch.object(Path, "home", return_value=Path(home)):
                with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": cfg}):
                    self.assertIsNone(feeds.claude_plan())          # neither file yet
                    put(home, "claude_pro")
                    self.assertEqual(feeds.claude_plan(), "Pro")    # env dir has no file: falls back to ~
                    put(cfg, "claude_max")
                    self.assertEqual(feeds.claude_plan(), "Max")    # env dir wins
                    self.assertEqual(feeds.claude_plan(home), "Pro")  # explicit home is untouched
                env = dict(os.environ)
                env.pop("CLAUDE_CONFIG_DIR", None)
                with mock.patch.dict(os.environ, env, clear=True):
                    self.assertEqual(feeds.claude_plan(), "Pro")    # unset: unchanged


class PcOverWs(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = mock.patch.dict(os.environ, {"STATSPAD_FAKE_PC": "1"})
        self.env.start()
        # W4: the usage refresh belongs to the Statsy module; it stays disabled in the config (no real Claude) but
        # counts as able to run here, so its messages aren't refused
        self.asst = mock.patch.object(modules.BY_ID["assistant"], "needs", None)
        self.asst.start()
        self.addCleanup(self.asst.stop)
        self.dir = tempfile.mkdtemp()
        self.app = server.make_app(CFG, self.dir)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.ws = await signed_in(self.client)

    async def asyncTearDown(self):
        await self.ws.close()
        await self.client.close()
        self.env.stop()

    async def recv_until(self, typ, cond=lambda m: True, limit=60):
        seen = []
        for _ in range(limit):
            m = await asyncio.wait_for(self.ws.receive_json(), 5)
            seen.append(m["type"])
            if m["type"] == typ and cond(m):
                return m
        raise AssertionError("no %s in %s" % (typ, seen))

    async def send(self, **m):
        await self.ws.send_json(m)

    async def test_pc_messages_need_their_permission(self):
        await self.ws.close()
        self.ws = await signed_in(self.client, perms=["view"])            # a view-only screen
        for t, need in (("volume", "media"), ("mute", "media"), ("audio_out", "media"), ("focus", "remote"),
                        ("clipboard", "remote")):
            await self.send(type=t, value=10, id=1001, text="x", on=True)
            m = await self.recv_until("result", lambda m: m["action"] == t)
            self.assertEqual((m["error"], m["need"]), ("not allowed", need))
        self.assertEqual(self.app["audio"].b.calls, [])
        self.assertEqual(self.app["wins"].b.calls, [])

    async def test_volume_set_and_reported_back(self):
        hello = await self.recv_until("hello")
        self.assertTrue(hello["pc"]["audio"])
        await self.send(type="volume", value=35)
        m = await self.recv_until("audio", lambda m: m["volume"] == 35)
        self.assertFalse(m["muted"])
        await self.send(type="mute", on=True)
        await self.recv_until("audio", lambda m: m["muted"])
        await self.send(type="volume", value=250)
        m = await self.recv_until("result", lambda m: m["action"] == "volume")
        self.assertIn("0-100", m["error"])
        self.assertEqual(self.app["audio"].b.vol, 35)

    async def test_audio_output_switch(self):
        await self.send(type="audio_out", id="{0.0.0.00000000}.{evil}")
        m = await self.recv_until("result", lambda m: m["action"] == "audio_out")
        self.assertEqual(m["error"], "unknown output")
        await self.send(type="audio_out", id="{0.0.0.00000000}.{fake-3}")
        m = await self.recv_until("audio", lambda m: any(o["default"] and o["id"].endswith("{fake-3}") for o in m["outputs"]))
        self.assertEqual(len(m["outputs"]), 3)
        self.assertEqual(self.app["audio"].b.calls, [("default", "{0.0.0.00000000}.{fake-3}")])

    @WINDOWS_FEATURES
    async def test_window_list_and_focus(self):
        await self.send(type="windows")
        m = await self.recv_until("windows")
        self.assertEqual(m["items"][0]["title"], "Weekly report.docx - Word")
        await self.send(type="focus", id=31337)
        r = await self.recv_until("result", lambda m: m["action"] == "focus")
        self.assertEqual(r["error"], "unknown window")
        await self.send(type="focus", id=1005)
        r = await self.recv_until("result", lambda m: m["action"] == "focus")
        self.assertTrue(r["ok"])
        self.assertEqual(self.app["wins"].b.calls, [("focus", 1005)])

    @WINDOWS_FEATURES
    async def test_clipboard_only_when_switched_on(self):
        await self.send(type="clipboard", text="hello")
        r = await self.recv_until("result", lambda m: m["action"] == "clipboard")
        self.assertIn("off in Settings", r["error"])
        self.assertEqual(self.app["clip"].b.text, "Meeting moved to 15:30, room 2B.")
        await self.send(type="settings", patch={"features": {"clipboard": True}})
        m = await self.recv_until("clipboard", lambda m: m.get("on"))  # the PC's text arrives once it's on
        self.assertEqual(m["text"], "Meeting moved to 15:30, room 2B.")
        await self.send(type="clipboard", text="Takim në orën 9, çdo të hënë")
        r = await self.recv_until("result", lambda m: m["action"] == "clipboard")
        self.assertTrue(r["ok"])
        self.assertEqual(self.app["clip"].b.text, "Takim në orën 9, çdo të hënë")
        await self.send(type="clipboard", text="x" * (pc.CLIP_MAX + 1))
        r = await self.recv_until("result", lambda m: m["action"] == "clipboard")
        self.assertFalse(r["ok"])
        await self.send(type="settings", patch={"features": {"clipboard": False}})
        m = await self.recv_until("clipboard", lambda m: not m.get("on"))
        self.assertEqual(m["text"], "")

    async def test_usage_refresh_rate_limited(self):
        await self.send(type="usage_refresh")
        m = await self.recv_until("usage", lambda m: m["refreshed"] > 0)
        await self.send(type="usage_refresh")
        r = await self.recv_until("result", lambda m: m["action"] == "usage_refresh")
        self.assertEqual(r["error"], "Refreshed less than a minute ago")
        self.app["rt"]["usage_refreshed"] -= 61  # a minute later it is allowed again
        await self.send(type="usage_refresh")
        await self.recv_until("usage", lambda x: x["refreshed"] > m["refreshed"] - 30)

    async def test_icon_and_screen_routes(self):
        r = await self.client.get("/winicon?id=1001")
        self.assertEqual(r.status, 401)
        r = await self.client.get("/winicon?t=" + self.ws.ticket + "&id=1001")  # fake windows have no icon: the page draws a badge
        self.assertEqual(r.status, 404)
        r = await self.client.get("/screen?token=tok")  # v2.5: the screen peek route is gone entirely
        self.assertEqual(r.status, 404)
        await self.send(type="settings", patch={"features": {"screen": True}})
        m = await self.recv_until("settings")
        self.assertIn("unknown setting", m["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
