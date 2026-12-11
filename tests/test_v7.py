# SPDX-License-Identifier: AGPL-3.0-or-later
"""v2.7: Remote pointer smoothness (glide, sub-pixel remainders, velocity gain, pointer settings)."""
import asyncio
import os
import tempfile
import time
import unittest
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from statspad import remote
from statspad import server
from statspad import settings
from tests.helpers import signed_in
from tests.test_v5 import CFG, Clock


def play(g, until, tick=0.004, start=0.0):
    """Steps a Glide on a fake timeline; returns [(t, dx, dy)] of non-zero steps."""
    out, t = [], start
    while t <= until:
        dx, dy = g.step(t)
        if dx or dy:
            out.append((t, dx, dy))
        t += tick
    return out


class GlideLogic(unittest.TestCase):
    def test_one_message_becomes_many_small_steps_over_its_span(self):
        g = remote.Glide()
        g.feed(40.0, -20.0, 0.016, 0.0)
        steps = play(g, 0.2)
        self.assertEqual((sum(s[1] for s in steps), sum(s[2] for s in steps)), (40, -20))   # nothing lost
        self.assertGreaterEqual(len(steps), 4)
        self.assertLessEqual(max(abs(s[1]) for s in steps), 12)
        first, last = steps[0][0], steps[-1][0]
        self.assertGreaterEqual(first, g.BUFFER - 1e-9)                  # starts after the jitter buffer
        self.assertLessEqual(last - first, 0.016 + 0.005)                 # plays over the finger's own time

    def test_subpixel_remainders_add_up(self):
        g = remote.Glide()
        t = 0.0
        for _ in range(60):                     # 0.3 px per 16 ms: rounding per message would never move
            g.feed(0.3, -0.7, 0.016, t)
            t += 0.016
        steps = play(g, 2.0)
        self.assertEqual(sum(s[1] for s in steps), 18)                   # 60 * 0.3
        self.assertEqual(sum(s[2] for s in steps), -42)                  # 60 * -0.7
        self.assertTrue(all(abs(s[1]) <= 1 and abs(s[2]) <= 1 for s in steps))

    def test_steady_finger_gives_steady_pointer(self):
        g, steps, t, feed_t = remote.Glide(), [], 0.0, 0.0
        while t < 1.0:                           # 6 px every 16.7 ms, arriving with up to 12 ms of jitter
            while feed_t <= t:
                g.feed(6.0, 0.0, 1 / 60.0, feed_t + (0.012 if int(feed_t * 60) % 3 == 0 else 0.0))
                feed_t += 1 / 60.0
            dx, _ = g.step(t)
            steps.append(dx)
            t += 0.004
        mid = steps[30:220]
        per_frame = [sum(mid[i:i + 2]) for i in range(0, len(mid) - 1, 2)]   # ~8 ms frames (120 Hz)
        self.assertEqual(sum(1 for f in per_frame if f == 0), 0)        # never stalls
        self.assertLessEqual(max(per_frame) - min(per_frame), 2)

    def test_catches_up_after_a_burst(self):
        g = remote.Glide()
        for i in range(10):                      # 10 messages (167 ms of finger) arrive at once
            g.feed(5.0, 0.0, 1 / 60.0, 0.0)
        steps = play(g, 0.5)
        self.assertEqual(sum(s[1] for s in steps), 50)
        self.assertLess(steps[-1][0], 0.024 + 0.167 - 0.02)            # faster than real time until under MAX_LAG

    def test_new_stroke_forgets_old_fractions_and_clear_stops(self):
        g = remote.Glide()
        g.feed(0.6, 0.0, 0.016, 0.0)
        play(g, 0.1)
        g.feed(0.6, 0.0, 0.016, 1.0)            # after 1 s idle: fresh stroke, the 0.6 left over is dropped
        self.assertEqual(sum(s[1] for s in play(g, 1.2, start=1.0)), 0)
        g.feed(100.0, 0.0, 0.1, 2.0)
        play(g, 2.05, start=2.0)
        g.clear()
        self.assertEqual(play(g, 3.0, start=2.05), [])


class Gain(unittest.TestCase):
    def test_curve_and_settings(self):
        self.assertAlmostEqual(remote.gain(0), 1.4)
        self.assertAlmostEqual(remote.gain(10), 4.6)                     # capped
        self.assertAlmostEqual(remote.gain(10, accel=False), 2.4)
        self.assertAlmostEqual(remote.gain(0, speed=170), 1.4 * 1.7)
        self.assertLess(remote.gain(0.2), remote.gain(1.0))

    def test_remote_applies_smoothed_gain_and_keeps_rules(self):
        clock, inp = Clock(), remote.FakeInput()
        r = remote.Remote(inp, True, clock, smooth=False)
        self.assertRaises(PermissionError, r.move, 5, 0, 16)
        r.turn_on("ipad", 2)
        r.move(10, 0, 20)                        # 0.5 pt/ms -> 1.4 + 1.1 = 2.5x
        self.assertEqual(inp.log[-1], ("move", 25, 0))
        clock.t += 0.02
        r.move(10, 0, 20)
        self.assertEqual(inp.log[-1], ("move", 25, 0))
        r.accel, r.speed = False, 60
        r.move(10, 5, 16)
        self.assertEqual(inp.log[-1], ("move", 14, 7))                  # 2.4 * 0.6 = 1.44x
        r.move(7, 3)                             # an older page (no ms): pixels as sent
        self.assertEqual(inp.log[-1], ("move", 7, 3))
        for bad in ((5, 0, 0), (5, 0, 251), (5, 0, "16"), (5, 0, True), (601, 0, 16), (0.5, float("inf"), 16)):
            self.assertRaises(ValueError, r.move, *bad)

    def test_glide_thread_delivers_everything_and_off_stops_it(self):
        inp = remote.FakeInput()
        r = remote.Remote(inp, True)
        r.turn_on("ipad", 2)
        for _ in range(10):
            r.move(3.0, -1.0, 16)
        want = sum(3.0 * remote.gain(0.1975) for _ in range(10))
        end = time.monotonic() + 3                                       # a slow CI runner: wait for the glide
        while time.monotonic() < end and abs(sum(e[1] for e in list(inp.log)) - want) > 12:
            time.sleep(0.05)
        time.sleep(0.1)
        self.assertGreaterEqual(len(inp.log), 5)                        # many small steps, not one jump
        total = (sum(e[1] for e in inp.log), sum(e[2] for e in inp.log))
        self.assertAlmostEqual(total[0], want, delta=12)
        self.assertLess(total[1], 0)
        n = len(inp.log)
        r.move(300, 0, 250)
        r.turn_off()
        time.sleep(0.3)
        self.assertLessEqual(sum(e[1] for e in inp.log[n:]), 30)        # stopped mid-glide


class PointerSettings(unittest.TestCase):
    def test_validation(self):
        self.assertEqual(settings.SPEEDS, remote.SPEEDS)
        self.assertEqual(settings.validate_patch({"remote": {"speed": 130, "accel": False}}),
                         {"remote": {"speed": 130, "accel": False}})
        for bad in ({"remote": {"speed": 101}}, {"remote": {"speed": True}}, {"remote": {"speed": "100"}},
                    {"remote": {"accel": 1}}, {"remote": {"gain": 3}}):
            self.assertRaises(ValueError, settings.validate_patch, bad)


class PointerOverWs(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = mock.patch.dict(os.environ, {"STATSPAD_FAKE_PC": "1"})
        self.env.start()
        self.app = server.make_app(CFG, tempfile.mkdtemp())
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.ws = await signed_in(self.client)

    async def asyncTearDown(self):
        await self.ws.close()
        await self.client.close()
        self.env.stop()

    async def test_speed_setting_reaches_the_pointer(self):
        r = self.app["remote"]
        self.assertEqual((r.speed, r.accel), (100, True))
        await self.ws.send_json({"type": "settings", "patch": {"remote": {"speed": 170, "accel": False}}})
        for _ in range(40):
            m = await asyncio.wait_for(self.ws.receive_json(), 5)
            if m["type"] == "settings":
                break
        self.assertEqual((r.speed, r.accel), (170, False))
        await self.ws.send_json({"type": "remote", "op": "on"})
        await asyncio.sleep(0.05)
        for _ in range(6):
            await self.ws.send_json({"type": "remote", "op": "move", "dx": 2.5, "dy": 0, "ms": 16})
        viewer = await signed_in(self.client, perms=["view"])            # a screen without remote: ignored
        await viewer.send_json({"type": "remote", "op": "move", "dx": 2.5, "dy": 0, "ms": 16})
        await asyncio.sleep(0.3)
        self.assertEqual(sum(e[1] for e in r.b.log if e[0] == "move"), 61)   # 6 * 2.5 * 2.4 * 1.7 = 61.2


ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//t//t//EN
BEGIN:VEVENT
UID:past
DTSTART:20261130T090000Z
DTEND:20261130T100000Z
SUMMARY:Past
END:VEVENT
BEGIN:VEVENT
UID:flight
DTSTART:20261223T080000Z
DTEND:20261223T100000Z
SUMMARY:Flight
END:VEVENT
BEGIN:VEVENT
UID:far
DTSTART:20270301T080000Z
DTEND:20270301T100000Z
SUMMARY:Too far
END:VEVENT
END:VCALENDAR
"""


class CalendarRange(unittest.TestCase):
    def setUp(self):
        import datetime as dt
        from statspad import feeds
        self.feeds, self.tz = feeds, dt.timezone.utc
        self.now = dt.datetime(2026, 12, 2, 12, 0, tzinfo=self.tz)

    def test_empty_week_still_has_next_up_to_60_days(self):
        v = self.feeds.calendar_view(ICS, 7, now=self.now, tz=self.tz)
        self.assertEqual((v["events"], v["days"]), ([], 7))
        self.assertEqual(v["next"]["title"], "Flight")
        v = self.feeds.calendar_view(ICS, 30, now=self.now, tz=self.tz)
        self.assertEqual([e["title"] for e in v["events"]], ["Flight"])
        import datetime as dt
        v = self.feeds.calendar_view(ICS, 7, now=dt.datetime(2026, 12, 24, tzinfo=self.tz), tz=self.tz)
        self.assertIsNone(v["next"])                                     # March is beyond 60 days

    def test_days_setting(self):
        self.assertEqual(settings.defaults(CFG)["calendar"], {"days": 7})
        self.assertEqual(settings.validate_patch({"calendar": {"days": 30}}), {"calendar": {"days": 30}})
        for bad in ({"calendar": {"days": 10}}, {"calendar": {"days": "7"}}, {"calendar": {"days": True}},
                    {"calendar": {"url": "x"}}):
            self.assertRaises(ValueError, settings.validate_patch, bad)


if __name__ == "__main__":
    unittest.main()


class LaunchDefaults(unittest.TestCase):
    def test_claude_usage_is_opt_in(self):
        # the Claude usage check asks Anthropic, so it stays off until a person turns it on; Codex usage reads local files
        self.assertFalse(settings.defaults({})["usage"]["claude"])
        self.assertTrue(settings.defaults({"usage": {"claude": True}})["usage"]["claude"])
        self.assertFalse(settings.defaults({"usage": False})["usage"]["claude"])

    def test_requests_name_the_app(self):
        from statspad import __version__, feeds
        self.assertEqual(feeds.UA, {"User-Agent": "Statspad/" + __version__})
