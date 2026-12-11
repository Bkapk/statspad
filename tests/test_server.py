# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests: allow-list, sign-in, config validation, key parsing, GPU parser, HTTP + WS handlers, to-do,
feeds parsers, assistant marker allowlist. Never presses a key, launches anything, calls Claude or the network.
Run: .venv\\Scripts\\python -m unittest -v test_server"""
import asyncio
import datetime as dt
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from statspad import assistant
from statspad import feeds
from statspad import paths
from statspad import server
from statspad.todo import Todo
from tests.helpers import WINDOWS_FEATURES, signed_in

CFG = {"lhm_url": "", "actions": [
    {"id": "mute", "label": "Mute", "group": "Media", "icon": "mute", "type": "volume", "key": "mute"},
    {"id": "tm", "label": "Task Manager", "type": "hotkey", "keys": "ctrl+shift+esc"}],
    # no network feeds, no Claude/Codex reads, no media session; the assistant may only press "mute"
    "location": None, "markets": [], "usage": False, "media": False, "pc": False,
    "assistant": {"enabled": True, "actions": ["mute"]}}


class Logic(unittest.TestCase):
    def setUp(self):
        self.fired = []
        self.actions = server.load_actions(CFG)
        self.actions["mute"]["run"] = lambda: self.fired.append("mute")

    def test_allowlisted_action_runs(self):
        self.assertEqual(server.do_action(self.actions, {"action": "mute"}), (True, None))
        self.assertEqual(self.fired, ["mute"])

    def test_unknown_action_rejected(self):
        for aid in ("rm -rf", "notepad.exe", None, ["mute"], "__proto__"):
            self.assertEqual(server.do_action(self.actions, {"action": aid}), (False, "unknown action"))
        for msg in ("mute", None, ["mute"]):
            self.assertEqual(server.do_action(self.actions, msg), (False, "unknown action"))
        self.assertEqual(self.fired, [])

    def test_bad_config_refused(self):
        for a in ({"id": "x", "type": "shell", "cmd": "dir"}, {"id": "x", "type": "hotkey", "keys": "ctrl+nope"},
                  {"id": "bad id!", "type": "volume", "key": "up"}, {"id": "x", "type": "media", "key": "rewind"}):
            with self.assertRaises(SystemExit):
                server.load_actions({"actions": [a]})
        with self.assertRaises(SystemExit):
            server.load_actions({"actions": [CFG["actions"][0], CFG["actions"][0]]})

    def test_combo(self):
        self.assertEqual(server.parse_combo("ctrl+shift+esc"), [0x11, 0x10, 0x1B])
        self.assertEqual(server.parse_combo("win+f12"), [0x5B, 0x7B])

    def test_gpu_parser(self):
        tree = {"Text": "Sensor", "Children": [{"Text": "PC", "Children": [{"Text": "NVIDIA RTX 3070", "Children": [
            {"Text": "Temperatures", "Children": [{"Text": "GPU Core", "Value": "61,0 °C", "Children": []}]},
            {"Text": "Load", "Children": [{"Text": "GPU Core", "Value": "37.0 %", "Children": []}]},
            {"Text": "Data", "Children": [{"Text": "GPU Memory Used", "Value": "4.1 GB", "Children": []},
                                          {"Text": "GPU Memory Total", "Value": "8192 MB", "Children": []}]}]}]}]}
        g = server.parse_gpu(tree)
        self.assertEqual((g["name"], g["load"], g["temp"], g["vram_total_mb"]), ("NVIDIA RTX 3070", 37.0, 61.0, 8192.0))
        self.assertAlmostEqual(g["vram_used_mb"], 4198.4)
        self.assertIsNone(server.parse_gpu({"Text": "x", "Children": []}))
        self.assertIsNone(server.fetch_gpu("http://127.0.0.1:9/data.json"))  # LHM off -> None, no exception

    def test_brand_icons_present(self):
        for n in ("favicon.ico", "favicon-32.png", "apple-touch-icon-180.png", "apple-touch-icon-152.png",
                  "icon-192.png", "icon-512.png", "icon-maskable-512.png"):
            data = (paths.web_dir() / "icons" / n).read_bytes()
            self.assertTrue(data.startswith(b"\x89PNG") or n.endswith(".ico"), n)


class Http(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        app = server.make_app(CFG, data_dir=self.tmp.name)
        self.app = app
        self.fired = []
        app["actions"]["mute"]["run"] = lambda: self.fired.append(1)
        self.c = TestClient(TestServer(app))
        await self.c.start_server()

    async def asyncTearDown(self):
        await self.c.close()
        self.tmp.cleanup()

    async def test_page(self):
        r = await self.c.get("/", allow_redirects=False)
        self.assertEqual((r.status, r.headers["Location"]), (302, "/setup"))               # first run: setup
        self.app["onboard"].finish()
        r = await self.c.get("/")
        self.assertEqual(r.status, 200)
        page = await r.text()
        self.assertIn("apple-mobile-web-app-capable", page)
        self.assertIn('href="/manifest.webmanifest"', page)
        self.assertEqual((await self.c.get("/auth?token=x")).status, 404)                 # the old token check is gone
        for u in ("/icon.png", "/apple-touch-icon.png", "/icons/icon-192.png", "/icons/apple-touch-icon-152.png"):
            self.assertEqual((await self.c.get(u)).content_type, "image/png", u)
        self.assertEqual((await self.c.get("/favicon.ico")).status, 200)
        m = await self.c.get("/manifest.webmanifest")
        self.assertEqual(m.content_type, "application/manifest+json")
        icons = json.loads(await m.text())["icons"]
        self.assertIn("maskable", [i["purpose"] for i in icons])
        for i in icons:
            self.assertEqual((await self.c.get(i["src"])).status, 200, i["src"])

    @WINDOWS_FEATURES
    async def test_ws(self):
        ws = await self.c.ws_connect("/ws")
        self.assertEqual((await ws.receive_json(timeout=3))["type"], "challenge")
        await ws.send_json({"type": "auth", "sid": "s0123456789abcdef", "mac": "0" * 64})
        self.assertEqual((await ws.receive_json(timeout=3))["error"], "unpaired")
        ws = await signed_in(self.c)
        hello = await ws.receive_json(timeout=3)
        self.assertEqual(hello["type"], "hello")
        self.assertEqual([b["id"] for b in hello["buttons"]], ["mute", "tm"])
        self.assertEqual(hello["pages"], ["home", "system", "media", "assistant", "usage", "weather", "markets", "today", "clock", "remote", "settings"])
        self.assertEqual([a["id"] for a in hello["assistant"]["actions"]], ["mute"])
        seen = set()
        while not {"stats", "todo", "chat_history", "calendar"} <= seen:
            seen.add((await ws.receive_json(timeout=3))["type"])
        await ws.send_str(json.dumps({"action": "mute"}))
        res = await self._result(ws)
        self.assertTrue(res["ok"])
        await ws.send_str(json.dumps({"action": "shutdown"}))
        self.assertEqual((await self._result(ws))["error"], "unknown action")
        self.assertEqual(self.fired, [1])
        await ws.close()

    async def test_todo_over_ws(self):
        ws = await signed_in(self.c)
        await ws.send_str(json.dumps({"type": "todo", "op": "add", "text": "  Buy   milk "}))
        v = await self._todo(ws, 1)
        self.assertEqual(v["items"][0]["text"], "Buy milk")
        await ws.send_str(json.dumps({"type": "todo", "op": "toggle", "id": v["items"][0]["id"]}))
        await self._todo(ws, 1, done=1)
        self.assertTrue(Path(self.tmp.name, "todo.json").exists())
        await ws.send_str(json.dumps({"type": "todo", "op": "toggle", "id": "nope"}))
        self.assertEqual((await self._result(ws))["error"], "not found")
        await ws.close()

    async def test_media_and_buttons_need_their_permission(self):
        ws = await signed_in(self.c, perms=["view"])
        for msg in ({"type": "media", "op": "play_pause"}, {"action": "mute"}, {"type": "remote", "op": "on"}):
            await ws.send_str(json.dumps(msg))
            self.assertEqual((await self._result(ws))["error"], "not allowed")
        self.assertEqual(self.fired, [])
        await ws.close()

    async def test_art_route(self):
        ws = await signed_in(self.c)
        self.assertEqual((await self.c.get("/art?t=bad&k=1")).status, 401)
        self.assertEqual((await self.c.get("/art?t=%s&k=1" % ws.ticket)).status, 404)
        self.app["media"].art = ("abc", b"\xff\xd8jpeg")
        r = await self.c.get("/art?t=%s&k=abc" % ws.ticket)
        self.assertEqual((r.status, r.content_type), (200, "image/jpeg"))
        self.assertEqual((await self.c.get("/art?t=%s&k=other" % ws.ticket)).status, 404)
        await ws.close()
        await asyncio.sleep(0.05)
        self.assertEqual((await self.c.get("/art?t=%s&k=abc" % ws.ticket)).status, 401)   # ticket died with the session

    @WINDOWS_FEATURES
    async def test_assistant_markers_only_allowlist(self):
        r = await server.run_marker(self.app, "run", "mute")
        self.assertTrue(r["ok"])
        self.assertEqual(self.fired, [1])
        r = await server.run_marker(self.app, "run", "tm")  # a real button, but not on the assistant list
        self.assertEqual((r["ok"], r["error"]), (False, "not allowed"))
        r = await server.run_marker(self.app, "run", "cmd /c del")
        self.assertFalse(r["ok"])
        self.assertEqual(self.fired, [1])
        r = await server.run_marker(self.app, "todo", "Call the bank")
        self.assertTrue(r["ok"])
        self.assertEqual(self.app["todo"].view()["items"][-1]["text"], "Call the bank")

    @WINDOWS_FEATURES
    async def test_assistant_reply_flow(self):
        """Fake CLI output: markers in the reply run through the server's allowlist, at most 3."""
        asst = self.app["assistant"]
        reply = "Muting.\n[[run:mute]]\n[[run:tm]]\n[[todo:a]]\n[[todo:b]]"

        async def fake_cli(cmd, stdin_text, on_event):
            self.assertEqual(cmd[cmd.index("--tools") + 1], "")
            await on_event({"type": "result", "subtype": "success", "is_error": False, "result": reply})
            return True, None
        asst.run_cli = fake_cli
        asst.exe = "claude"

        async def noop(t):
            pass
        e = await asst.ask("mute it", self.app["actions"], {}, noop, lambda ev: None,
                           lambda k, v: server.run_marker(self.app, k, v))
        self.assertEqual(e["text"], "Muting.")
        self.assertEqual([(d["kind"], d["ok"]) for d in e["done"]], [("run", True), ("run", False), ("todo", True)])
        self.assertEqual(self.fired, [1])

    async def _todo(self, ws, total, done=0):
        while True:
            m = await ws.receive_json(timeout=3)
            if m["type"] == "todo" and m["total"] == total and m["done"] == done:
                return m

    async def _result(self, ws):
        while True:
            m = await ws.receive_json(timeout=3)
            if m["type"] == "result":
                return m


class Todos(unittest.TestCase):
    def test_ops_and_rollover(self):
        with tempfile.TemporaryDirectory() as d:
            day = ["2026-12-01"]
            t = Todo(Path(d) / "todo.json", today=lambda: day[0])
            for x in ("a", "b", "c"):
                self.assertEqual(t.apply({"op": "add", "text": x}, "owner"), (True, None))
            ids = [i["id"] for i in t.view()["items"]]
            self.assertEqual(t.apply({"op": "add", "text": "  "}, "owner"), (False, "empty"))
            t.apply({"op": "toggle", "id": ids[0]}, "owner")
            t.apply({"op": "move", "id": ids[2], "to": 0}, "owner")
            self.assertEqual([i["text"] for i in t.view()["items"]], ["c", "a", "b"])
            self.assertEqual(t.apply({"op": "move", "id": ids[2], "to": "0"}, "owner"), (False, "bad index"))
            self.assertEqual(t.apply({"op": "move", "id": ids[2], "to": True}, "owner"), (False, "bad index"))
            self.assertEqual(t.apply({"op": "rm"}, "owner"), (False, "bad op"))
            t.apply({"op": "delete", "id": ids[1]}, "owner")
            self.assertEqual(t.view()["total"], 2)
            day[0] = "2026-12-02"  # next day: finished "a" dropped, "c" carried over
            t2 = Todo(Path(d) / "todo.json", today=lambda: day[0])
            v = t2.view()
            self.assertEqual([(i["text"], i.get("carried")) for i in v["items"]], [("c", True)])
            self.assertEqual(v["date"], "2026-12-02")
            for i in range(45):
                t2.apply({"op": "add", "text": "x%d" % i}, "owner")
            self.assertEqual(t2.view()["total"], 40)
            self.assertEqual(t2.apply({"op": "add", "text": "y"}, "owner"), (False, "list full"))


class Feeds(unittest.TestCase):
    def test_weather(self):
        now = 1764590400
        d = {"utc_offset_seconds": 3600,
             "current": {"temperature_2m": -4.6, "apparent_temperature": -8, "weather_code": 0, "is_day": 0},
             "daily": {"time": [now, now + 86400], "weather_code": [3, 61], "temperature_2m_max": [2, 5],
                       "temperature_2m_min": [-6, 0], "sunrise": [now + 25000, now + 111000],
                       "sunset": [now + 56000, now + 142000], "precipitation_probability_max": [0, 80]},
             "hourly": {"time": [now - 7200 + 3600 * i for i in range(10)], "temperature_2m": list(range(10)),
                        "weather_code": [0] * 10}}
        w = feeds.parse_weather(d, "London", now)
        self.assertEqual((w["temp"], w["icon"], w["is_day"]), (-4.6, "sun", False))
        self.assertEqual([x["icon"] for x in w["days"]], ["cloud", "rain"])
        self.assertEqual(len(w["hours"]), 9)
        self.assertEqual(w["hours"][0]["t"], now - 3600)
        self.assertEqual(w["sun"][0], {"rise": now + 25000, "set": now + 56000})
        self.assertEqual(feeds.weather_icon(95), "storm")

    def test_chart(self):
        now = time.time()
        d = {"chart": {"result": [{"meta": {"symbol": "NVDA", "regularMarketPrice": 110.0, "chartPreviousClose": 100.0,
                                            "currency": "USD",
                                            "currentTradingPeriod": {"regular": {"start": now - 60, "end": now + 60}}},
                                   "indicators": {"quote": [{"close": [100 + i * 0.1 if i % 7 else None
                                                                       for i in range(100)]}]}}]}}
        q = feeds.parse_chart(d, "NVIDIA")
        self.assertEqual((q["label"], q["price"], q["currency"], q["open"]), ("NVIDIA", 110.0, "USD", True))
        self.assertAlmostEqual(q["pct"], 10.0)
        self.assertLessEqual(len(q["spark"]), 49)

    def test_ics(self):
        tz = dt.timezone(dt.timedelta(hours=1))
        now = dt.datetime(2026, 12, 1, 9, 0, tzinfo=tz)
        ics = "\r\n".join([
            "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//t//t//EN",
            "BEGIN:VEVENT", "UID:1", "DTSTART:20261201T100000Z", "DTEND:20261201T110000Z", "SUMMARY:Standup",
            "RRULE:FREQ=DAILY;COUNT=10", "LOCATION:Office", "END:VEVENT",
            "BEGIN:VEVENT", "UID:2", "DTSTART;VALUE=DATE:20261202", "DTEND;VALUE=DATE:20261203", "SUMMARY:Holiday",
            "END:VEVENT",
            "BEGIN:VEVENT", "UID:3", "DTSTART:20261201T060000Z", "DTEND:20261201T070000Z", "SUMMARY:Already over",
            "END:VEVENT",
            "BEGIN:VEVENT", "UID:4", "DTSTART:20261220T100000Z", "DTEND:20261220T110000Z", "SUMMARY:Too far",
            "END:VEVENT",
            "END:VCALENDAR", ""])
        ev = feeds.parse_ics(ics, now=now, days=4, tz=tz)
        titles = [e["title"] for e in ev]
        self.assertEqual(titles.count("Standup"), 4)
        self.assertIn("Holiday", titles)
        self.assertNotIn("Already over", titles)
        self.assertNotIn("Too far", titles)
        self.assertEqual(ev[0]["where"], "Office")
        self.assertTrue([e for e in ev if e["title"] == "Holiday"][0]["all_day"])

    def test_claude_usage(self):
        ev = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
            "five_hour": {"utilization": 0.18, "resetsAt": 1764600000},
            "seven_day": {"utilization": 0.273, "resetsAt": 1765000000}}}}
        u = feeds.claude_usage_from_event(ev, now=5)
        self.assertEqual(u, {"session": {"pct": 18.0, "resets": 1764600000},
                             "week": {"pct": 27.3, "resets": 1765000000}, "updated": 5})
        self.assertIsNone(feeds.claude_usage_from_event({"type": "x"}))

    def test_codex_usage(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as home:
            self.assertIsNone(feeds.codex_usage(home, now))
            d = dt.date.fromtimestamp(now)
            day = Path(home, "sessions", "%04d" % d.year, "%02d" % d.month, "%02d" % d.day)
            day.mkdir(parents=True)
            line = {"timestamp": "x", "type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                "primary": {"used_percent": 42.0, "window_minutes": 300, "resets_at": now + 3600},
                "secondary": {"used_percent": 61.0, "window_minutes": 10080, "resets_at": now - 10}}}}
            (day / "rollout-1.jsonl").write_text('{"other":1}\n' + json.dumps(line) + "\n", encoding="utf-8")
            u = feeds.codex_usage(home, now)
            self.assertEqual((u["session"]["pct"], u["session"]["reset"]), (42.0, False))
            self.assertEqual((u["week"]["pct"], u["week"]["reset"]), (0.0, True))


class AssistantText(unittest.TestCase):
    def test_markers(self):
        self.assertEqual(assistant.markers("ok [[run:mute]] and [[todo: Call mum ]]"), [("run", "mute"), ("todo", "Call mum")])
        self.assertEqual(assistant.visible("Pausing.\n[[run:play_pause]]"), "Pausing.")
        self.assertEqual(assistant.visible("Pausing. [[run:pla"), "Pausing.")
        self.assertEqual(assistant.markers("[[shell:dir]] [[run:]]"), [])

    def test_cli_is_locked_down(self):
        cmd = assistant.base_cmd("claude", "sonnet", "sys")
        for flag in ("--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertEqual(cmd[cmd.index("--setting-sources") + 1], "")
        old = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = "x"
        try:
            self.assertNotIn("ANTHROPIC_API_KEY", assistant.child_env())
        finally:
            if old is None:
                del os.environ["ANTHROPIC_API_KEY"]
            else:
                os.environ["ANTHROPIC_API_KEY"] = old

    def test_unknown_assistant_action_refused(self):
        cfg = dict(CFG, assistant={"actions": ["mute", "shutdown"]})
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit):
                server.make_app(cfg, data_dir=d)


class LanAddresses(unittest.TestCase):
    def test_is_lan_refuses_wrapped_public_addresses_and_keeps_tailscale(self):
        from statspad import access
        for a in ("2002:c000:0204::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2", "8.8.8.8", "2606:4700::1111"):
            self.assertFalse(access.is_lan(a), a)
        for a in ("192.168.1.5", "10.0.0.2", "100.64.1.2", "100.100.100.100", "fd00::1", "fe80::1%eth0", "127.0.0.1",
                  "::ffff:192.168.1.5", "198.18.0.1"):
            self.assertTrue(access.is_lan(a), a)


if __name__ == "__main__":
    unittest.main(verbosity=2)
