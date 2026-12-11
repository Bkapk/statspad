# SPDX-License-Identifier: AGPL-3.0-or-later
"""v2.5 tests: artwork label colour contrast, battery parsing (DualSense reports, Logitech HID++ replies),
Remote safety (off by default, activation, inactivity timeout, rate limits, kill switch, bounds, plain text
only, disconnect), ping/pong latency echo, the Lock call (a stand-in, never the real LockWorkStation),
settings migration and validation, the microphone allowlist and the silent-mic error.
Everything runs on stand-ins: no real input, lock, device or microphone is touched.
Run: .venv\\Scripts\\python -m unittest -v tests.test_v5"""
import asyncio
import collections
import io
import os
import tempfile
import unittest
from unittest import mock

import psutil
from aiohttp.test_utils import TestClient, TestServer

from statspad import battery
from statspad import media
from statspad import platform
from statspad import remote
from statspad import server
from statspad import settings
from statspad import voice
from tests.helpers import WINDOWS_FEATURES, WINDOWS_ONLY, signed_in

CFG = {"lhm_url": "", "nvml": False, "actions": [
    {"id": "lock", "label": "Lock", "group": "System", "icon": "lock", "type": "hotkey", "keys": "win+l"},
    {"id": "lock2", "label": "Lock", "group": "System", "icon": "lock", "type": "lock"},
    {"id": "copy", "label": "Copy", "group": "System", "icon": "app", "type": "hotkey", "keys": "ctrl+c"}],
    "location": None, "markets": [], "usage": False, "media": False,
    "assistant": {"enabled": False, "actions": []}}


class Contrast(unittest.TestCase):
    def jpeg(self, rgb):
        from PIL import Image
        b = io.BytesIO()
        Image.new("RGB", (64, 64), rgb).save(b, "JPEG")
        return b.getvalue()

    def test_label_colour_is_readable_on_both_themes(self):
        for rgb in [(255, 229, 0), (20, 20, 160), (230, 30, 40), (0, 0, 0), (255, 255, 255), (30, 215, 96),
                    (128, 128, 128), (90, 60, 200), (0, 200, 220)]:
            c = media.art_colours(self.jpeg(rgb))
            for theme, bg in media.TILE_BG.items():
                hexv = c[theme]
                fg = tuple(int(hexv[i:i + 2], 16) for i in (1, 3, 5))
                self.assertGreaterEqual(round(media.contrast(fg, bg), 2), 4.5, (rgb, theme, hexv))

    def test_keeps_the_hue_when_it_can(self):
        c = media.art_colours(self.jpeg((230, 30, 40)))
        r, g, b = (int(c["light"][i:i + 2], 16) for i in (1, 3, 5))
        self.assertTrue(r > g and r > b, c)  # still red, only darker

    def test_contrast_formula(self):
        self.assertAlmostEqual(media.contrast((0, 0, 0), (255, 255, 255)), 21.0, places=1)
        self.assertAlmostEqual(media.contrast((255, 255, 255), (255, 255, 255)), 1.0, places=2)


class BatteryParsing(unittest.TestCase):
    def report(self, rid, pos, status, n=78):
        r = [0] * n
        r[0], r[pos] = rid, status
        return r

    def test_dualsense_bluetooth_and_usb(self):
        self.assertEqual(battery.parse_dualsense(self.report(0x31, 54, 0x06)), (65, False, False))
        self.assertEqual(battery.parse_dualsense(self.report(0x01, 53, 0x13, 64)), (35, True, False))
        self.assertEqual(battery.parse_dualsense(self.report(0x31, 54, 0x2A)), (100, False, True))
        self.assertEqual(battery.parse_dualsense(self.report(0x31, 54, 0x0A)), (100, False, False))
        self.assertEqual(battery.parse_dualsense(self.report(0x31, 54, 0x0F)), (100, False, False))  # clamped

    def test_dualsense_other_reports_ignored(self):
        self.assertIsNone(battery.parse_dualsense(self.report(0x11, 54, 0x06)))
        self.assertIsNone(battery.parse_dualsense([0x31, 0, 0]))
        self.assertIsNone(battery.parse_dualsense([]))
        self.assertIsNone(battery.parse_dualsense(None))

    def test_unified_battery(self):
        self.assertEqual(battery.parse_unified_battery(bytes([15, 2, 0, 0])), (15, False, False))  # MX Master 4 today
        self.assertEqual(battery.parse_unified_battery(bytes([80, 8, 1, 0])), (80, True, False))
        self.assertEqual(battery.parse_unified_battery(bytes([90, 8, 2, 0])), (90, True, False))
        self.assertEqual(battery.parse_unified_battery(bytes([100, 8, 3, 0])), (100, False, True))
        self.assertIsNone(battery.parse_unified_battery(bytes([200, 0, 0])))
        self.assertIsNone(battery.parse_unified_battery(b"\x10"))
        self.assertIsNone(battery.parse_unified_battery(None))

    def test_hidpp_request_and_errors(self):
        class Dev:
            def __init__(self, replies):
                self.replies, self.sent = list(replies), []

            def write(self, b):
                self.sent.append(bytes(b))

            def read(self, n, t):
                return self.replies.pop(0) if self.replies else []

        ok = [0x11, 2, 9, 0x1A, 15, 2, 0, 0] + [0] * 12
        other = [0x11, 1, 9, 0x1A, 99] + [0] * 15          # another device's reply: skipped
        d = Dev([other, ok])
        self.assertEqual(battery.HidPP(d).req(2, 9, 1, wait=0.5)[:3], bytes([15, 2, 0]))
        self.assertEqual(d.sent[0][:4], bytes([0x11, 2, 9, 0x1A]))
        self.assertEqual(len(d.sent[0]), 20)
        self.assertIsNone(battery.HidPP(Dev([[0x11, 3, 0xFF, 0, 0, 5] + [0] * 14])).req(3, 0, 0, wait=0.3))
        self.assertIsNone(battery.HidPP(Dev([[0x10, 4, 0x8F, 0, 0, 9, 0]])).req(4, 0, 0, wait=0.3))
        self.assertIsNone(battery.HidPP(Dev([])).req(5, 0, 0, wait=0.2))   # empty slot: timeout

    def test_sleeping_device_kept_one_poll_then_hidden(self):
        b = battery.Batteries()
        d = {"id": "logi-2-MX", "name": "MX", "pct": 50}
        self.assertEqual(b.settle([d]), [d])
        self.assertEqual(b.settle([]), [d])     # missed once: still shown
        self.assertEqual(b.settle([]), [])      # missed twice: hidden
        self.assertEqual(b.settle([d, dict(d)]), [d])  # duplicates collapse

    def test_kinds(self):
        self.assertEqual(battery.kind_of("MX Master 4"), "mouse")
        self.assertEqual(battery.kind_of("MX Keys S"), "keyboard")
        self.assertEqual(battery.kind_of("DualSense Edge"), "gamepad")


SBattery = collections.namedtuple("SBattery", "percent secsleft power_plugged")


class PcBattery(unittest.TestCase):
    """The laptop's own battery (psutil.sensors_battery, faked here): first row on a laptop, nothing on a desktop."""
    @staticmethod
    def sensor(pct, secs, plugged):
        sb = SBattery(pct, secs, plugged)                  # the shape psutil.sensors_battery() returns
        return lambda: sb

    def test_desktop_has_none(self):
        self.assertIsNone(battery.pc_battery(lambda: None))

        def broken():
            raise OSError("no sensor")
        self.assertIsNone(battery.pc_battery(broken))

    def test_discharging_with_time_left(self):
        d = battery.pc_battery(self.sensor(57.6, 3 * 3600 + 14 * 60 + 30, False))
        self.assertEqual(d, {"id": "pc", "name": "This PC", "kind": "laptop", "pct": 58, "charging": False,
                             "full": False, "left": 194, "source": "psutil"})
        self.assertIsNone(battery.pc_battery(self.sensor(40, psutil.POWER_TIME_UNKNOWN, False))["left"])  # estimating

    def test_plugged_in_and_full(self):
        d = battery.pc_battery(self.sensor(80, psutil.POWER_TIME_UNLIMITED, True))
        self.assertEqual((d["charging"], d["full"], d["left"]), (True, False, None))
        d = battery.pc_battery(self.sensor(100, psutil.POWER_TIME_UNLIMITED, True))
        self.assertEqual((d["charging"], d["full"], d["pct"]), (False, True, 100))

    @WINDOWS_FEATURES
    def test_unknown_percent_is_left_out_never_full(self):
        # Windows reports 255 for "unknown"; clamped, it read as 100 % and full on AC
        for plugged in (True, False):
            for pct in (255, 100.5, -1, None, float("nan"), "78", True):
                self.assertIsNone(battery.pc_battery(self.sensor(pct, psutil.POWER_TIME_UNLIMITED, plugged)),
                                  (pct, plugged))
        self.assertEqual(battery.pc_battery(self.sensor(0, 60, False))["pct"], 0)        # the edges still count
        self.assertEqual(battery.pc_battery(self.sensor(99.6, 60, True))["pct"], 100)
        b = battery.Batteries(self.sensor(255, psutil.POWER_TIME_UNLIMITED, True))
        with mock.patch.object(battery, "AVAILABLE", True), \
                mock.patch.object(b, "_read_logi", return_value=[{"id": "logi-2-MX", "name": "MX", "pct": 50}]), \
                mock.patch.object(b, "_read_sony", return_value=[]):
            self.assertEqual([d["id"] for d in b.read()], ["logi-2-MX"])                 # other rows unchanged

    @WINDOWS_FEATURES
    def test_first_row_and_desktop_unchanged(self):
        with mock.patch.object(battery, "AVAILABLE", False), \
                mock.patch.object(platform, "in_demo", return_value=False), \
                mock.patch.object(battery.paths, "env", return_value=None):
            self.assertIsNone(battery.make(lambda: None))                      # desktop without hidapi: as before
            b = battery.make(self.sensor(30, 600, False))
            self.assertEqual([d["id"] for d in b.read()], ["pc"])              # laptop: works without hidapi
            b.sensor = lambda: None
            self.assertIsNone(b.read())
        b = battery.Batteries(self.sensor(30, 600, False))
        with mock.patch.object(battery, "AVAILABLE", True), \
                mock.patch.object(b, "_read_logi", return_value=[{"id": "logi-2-MX", "name": "MX", "pct": 50}]), \
                mock.patch.object(b, "_read_sony", return_value=[]):
            self.assertEqual([d["id"] for d in b.read()], ["pc", "logi-2-MX"])
            b.sensor = lambda: None
            self.assertEqual([d["id"] for d in b.read()], ["logi-2-MX"])

    def test_demo_has_a_laptop_first(self):
        with mock.patch.object(platform, "in_demo", return_value=True):
            self.assertEqual(battery.make().read()[0]["id"], "pc")
        self.assertNotIn("pc", [d["id"] for d in battery.FakeBatteries().read()])   # STATSPAD_FAKE_PC lists unchanged


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class RemoteRules(unittest.TestCase):
    def setUp(self):
        self.clock, self.inp = Clock(), remote.FakeInput()
        self.r = remote.Remote(self.inp, True, self.clock, smooth=False)   # v2.7: moves inline (test_v7 covers the glide)

    def test_off_by_default_and_refuses_input(self):
        self.assertFalse(self.r.active)
        for f in (lambda: self.r.move(5, 5), lambda: self.r.click("left"), lambda: self.r.scroll(120),
                  lambda: self.r.type("hi")):
            self.assertRaises(PermissionError, f)
        self.assertEqual(self.inp.log, [])

    def test_activation_and_inputs(self):
        self.r.turn_on("ipad", 2)
        self.r.move(12, -7)
        self.r.click("left")
        self.r.click("left", double=True)
        self.r.click("right", double=True)   # double only for left
        self.r.scroll(-240, 0)
        self.r.type("Përshëndetje ç 👋")
        self.assertEqual(self.inp.log, [("move", 12, -7), ("click", "left", 1), ("click", "left", 2),
                                        ("click", "right", 1), ("scroll", -240, 0), ("type", "Përshëndetje ç 👋")])
        self.r.turn_off()
        self.assertRaises(PermissionError, self.r.move, 1, 1)
        self.assertEqual(self.r.ended, "switch")

    def test_inactivity_timeout(self):
        self.r.turn_on("ipad", 2)
        self.clock.t += 100
        self.r.move(1, 1)                    # input resets the timer
        self.clock.t += 119
        self.assertFalse(self.r.expired())
        self.assertEqual(self.r.state()["left"], 1)
        self.clock.t += 2
        self.assertTrue(self.r.expired())
        self.assertFalse(self.r.active)
        self.assertEqual(self.r.ended, "timeout")
        self.assertRaises(PermissionError, self.r.move, 1, 1)

    def test_rate_limits(self):
        self.r.turn_on("ipad", 2)
        burst = remote.LIMITS["click"][0]
        for _ in range(burst):
            self.r.click("left")
        self.assertRaises(OverflowError, self.r.click, "left")
        self.clock.t += 1                     # refills at the per-second rate
        self.r.click("left")
        sent = 0
        try:
            for _ in range(500):
                self.r.move(1, 0)
                sent += 1
        except OverflowError:
            pass
        self.assertEqual(sent, remote.LIMITS["move"][0])

    def test_bounds_and_plain_text_only(self):
        self.r.turn_on("ipad", 2)
        for bad in ((10000, 0), ("5", 0), (True, 0), (float("nan"), 0), (None, 0)):
            self.assertRaises(ValueError, self.r.move, *bad)
        self.assertRaises(ValueError, self.r.click, "middle")
        self.assertRaises(ValueError, self.r.click, "left", "yes")
        self.assertRaises(ValueError, self.r.scroll, 99999)
        for bad in ("", "x" * 201, "a\nb", "a\tb", "\x1b[A", "a\rb", "\x7f", 5, None):
            self.assertRaises(ValueError, self.r.type, bad)
        self.assertEqual(self.inp.log, [])

    def test_kill_switch(self):
        r = remote.make({"remote": False})
        self.assertFalse(r.state()["available"])
        self.assertRaises(ValueError, r.turn_on, "ipad", 2)
        self.assertRaises(PermissionError, r.move, 1, 1)

    def test_turning_on_is_rate_limited(self):
        for _ in range(remote.LIMITS["on"][0]):
            self.r.turn_on("ipad", 2)
        self.assertRaises(ValueError, self.r.turn_on, "ipad", 2)

    @WINDOWS_ONLY
    def test_sendinput_struct_size(self):
        import ctypes
        from statspad.platform import windows_input
        self.assertEqual(ctypes.sizeof(windows_input._INPUT), 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)


class SettingsV5(unittest.TestCase):
    def test_migrates_screen_tile_to_battery(self):
        old = {"features": {"clipboard": True, "screen": False},
               "home": [{"id": "media", "size": "large"}, {"id": "screen", "size": "large"}]}
        clean = settings.validate_patch(settings.migrate(old))
        self.assertEqual(clean["features"], {"clipboard": True})
        self.assertEqual(clean["home"][-1], {"id": "battery", "w": 2, "h": 1, "size": "medium"})

    def test_new_settings_validate(self):
        ok = settings.validate_patch({"name": "Alex", "perf": "normal", "voice": {"mic": "Microphone (USB Mic)"},
                                      "remote": {"minutes": 10}})
        self.assertEqual(ok["remote"], {"minutes": 10})
        self.assertEqual(settings.validate_patch({"name": ""})["name"], "")
        for bad in ({"name": "x" * 41}, {"name": "a\nb"}, {"perf": "turbo"}, {"remote": {"minutes": 0}},
                    {"remote": {"minutes": 11}}, {"remote": {"minutes": "2"}}, {"voice": {"mic": 5}},
                    {"voice": {"device": 3}}):
            self.assertRaises(ValueError, settings.validate_patch, bad)

    def test_defaults(self):
        d = settings.defaults({})
        self.assertEqual((d["name"], d["perf"], d["remote"]), ("", "low", {"minutes": 2, "speed": 100, "accel": True}))
        self.assertIn("battery", [t["id"] for t in d["home"]])
        self.assertIn("remote", d["pages"])


class Lock(unittest.TestCase):
    def test_lock_actions_call_lockworkstation_not_keys(self):
        calls = []
        with mock.patch.object(server, "LOCK", lambda: calls.append("lock")), \
                mock.patch.object(server, "press", lambda vks: calls.append(("press", vks))), \
                mock.patch.object(server.macros, "here", lambda: "win"):      # Win+L and copy: Windows buttons
            acts = server.load_actions(CFG)
            for aid in ("lock", "lock2"):
                ok, err = server.do_action(acts, {"action": aid})
                self.assertTrue(ok, err)
            self.assertEqual(calls, ["lock", "lock"])     # Win+L is never injected (Windows ignores it)
            server.do_action(acts, {"action": "copy"})
            self.assertEqual(calls[-1][0], "press")       # other hotkeys still press keys

    def test_lock_failure_is_reported(self):
        def boom():
            raise OSError("LockWorkStation failed (error 5)")
        with mock.patch.object(server, "LOCK", boom):
            ok, err = server.do_action(server.load_actions(CFG), {"action": "lock"})
        self.assertFalse(ok)


class Voice(unittest.TestCase):
    def test_silence_detected(self):
        v = voice.Voice({})
        v.fake_wav, v.last_peak = None, 5          # a quiet audio-interface input: peak 5 of 32768
        self.assertTrue(v.silent())
        v.last_peak = 237                          # a USB mic, room noise
        self.assertFalse(v.silent())


class OverWs(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = mock.patch.dict(os.environ, {"STATSPAD_FAKE_PC": "1"})
        self.env.start()
        self.dir = tempfile.mkdtemp()
        self.app = server.make_app(CFG, self.dir)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.ws = await signed_in(self.client)

    async def asyncTearDown(self):
        await self.ws.close()
        await self.client.close()
        self.env.stop()

    async def recv_until(self, typ, cond=lambda m: True, limit=80, ws=None):
        seen = []
        for _ in range(limit):
            m = await asyncio.wait_for((ws or self.ws).receive_json(), 5)
            seen.append(m["type"])
            if m["type"] == typ and cond(m):
                return m
        raise AssertionError("no %s in %s" % (typ, seen))

    async def send(self, ws=None, **m):
        await (ws or self.ws).send_json(m)

    async def test_ping_echoes_time(self):
        await self.ws.send_json({"type": "ping", "t": 12345.5})
        m = await self.recv_until("pong")
        self.assertEqual(m["t"], 12345.5)
        self.assertIsInstance(m["server"], float)
        await self.ws.send_json({"type": "ping", "t": "<script>"})
        self.assertIsNone((await self.recv_until("pong"))["t"])

    async def test_hello_has_server_times_and_battery(self):
        self.assertTrue(self.app["rt"]["started"] > 0)
        m = await self.recv_until("battery", lambda m: m["devices"])
        self.assertEqual({d["name"] for d in m["devices"]}, {"MX Master 4", "DualSense"})

    async def test_remote_needs_permission_and_activation(self):
        inp = self.app["remote"].b
        viewer = await signed_in(self.client, perms=["view", "media"])
        await self.send(ws=viewer, type="remote", op="on")
        m = await self.recv_until("result", lambda m: m["action"] == "remote", ws=viewer)
        self.assertEqual((m["error"], m["need"]), ("not allowed", "remote"))
        await viewer.close()
        await self.send(type="remote", op="move", dx=5, dy=5)
        m = await self.recv_until("result", lambda m: m["action"] == "remote")
        self.assertIn("Remote is off", m["error"])
        self.assertEqual(inp.log, [])
        await self.send(type="remote", op="on")
        st = await self.recv_until("remote", lambda m: m["active"])
        self.assertEqual(st["minutes"], 2)
        await self.send(type="remote", op="move", dx=5, dy=-3)
        await self.send(type="remote", op="click", button="left")
        await self.send(type="remote", op="type", text="hello")
        await self.send(type="remote", op="type", text="rm -rf\n")
        m = await self.recv_until("result", lambda m: m["action"] == "remote")
        self.assertIn("plain text", m["error"])
        await asyncio.sleep(0.2)   # v2.7: moves are glided out on their own thread, a few small steps each
        moves = [e for e in inp.log if e[0] == "move"]
        self.assertEqual([e for e in inp.log if e[0] != "move"], [("click", "left", 1), ("type", "hello")])
        self.assertEqual((sum(e[1] for e in moves), sum(e[2] for e in moves)), (5, -3))

    async def test_remote_off_when_owner_disconnects(self):
        await self.send(type="remote", op="on")
        await self.recv_until("remote", lambda m: m["active"])
        other = await signed_in(self.client)
        await self.ws.close()
        m = await self.recv_until("remote", lambda m: not m["active"], ws=other)
        self.assertEqual(m["ended"], "disconnect")
        await other.close()

    async def test_remote_minutes_setting(self):
        await self.send(type="settings", patch={"remote": {"minutes": 5}})
        m = await self.recv_until("remote", lambda m: m["minutes"] == 5)
        self.assertFalse(m["active"])

    async def test_mic_allowlist(self):
        with mock.patch.object(voice, "inputs", lambda: [("Microphone (USB Mic)", 15)]):
            await self.send(type="settings", patch={"voice": {"mic": "Anything Else"}})
            m = await self.recv_until("settings", lambda m: m.get("error"))
            self.assertIn("isn't connected", m["error"])
            await self.send(type="settings", patch={"voice": {"mic": "Microphone (USB Mic)"}})
            await self.recv_until("settings", lambda m: "voice" in (m.get("changed") or []))
        self.assertEqual(self.app["voice"].mic, "Microphone (USB Mic)")

    @WINDOWS_FEATURES
    async def test_lock_over_ws_uses_stand_in(self):
        calls = []
        with mock.patch.object(server, "LOCK", lambda: calls.append(1)):
            await self.ws.send_json({"action": "lock"})                # a button press, as the page sends it
            m = await self.recv_until("result", lambda m: m["action"] == "lock")
        self.assertTrue(m["ok"])
        self.assertEqual(calls, [1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
