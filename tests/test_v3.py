# SPDX-License-Identifier: AGPL-3.0-or-later
"""v2.2 tests: settings validation, voice over WS (fake mic + fake whisper server), media press coalescing,
assistant --effort flags, chart/geocode parsing. No real mic, media session, Claude or network.
Run: .venv\\Scripts\\python -m unittest -v tests.test_v3"""
import asyncio
import json
import os
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from statspad import assistant
from statspad import feeds
from statspad import media
from statspad import modules
from statspad import server
from statspad import settings
from statspad import voice
from tests.helpers import signed_in

CFG = {"lhm_url": "", "actions": [
    {"id": "mute", "label": "Mute", "group": "Media", "icon": "mute", "type": "volume", "key": "mute"}],
    "location": None, "markets": [], "usage": False, "media": False, "pc": False,
    "assistant": {"enabled": False, "actions": ["mute"]}}


class SettingsValidation(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = Path(self.dir) / "settings.json"

    def test_defaults_map_old_glance_page(self):
        d = settings.defaults({"pages": ["home", "glance", "clock"]})
        self.assertEqual(d["pages"], ["home", "system", "usage", "weather", "markets", "today", "clock", "remote", "settings"])

    def test_good_patch_saved_and_merged(self):
        s = settings.Settings({}, self.path)
        changed, err = s.apply({"theme": "dark", "assistant": {"effort": {"opus": "max"}}, "clock": {"style": "digital"}})
        self.assertIsNone(err)
        self.assertEqual(sorted(changed), ["assistant", "clock", "theme"])
        self.assertEqual(s.get("assistant", "effort"), {"opus": "max", "sonnet": "medium", "codex": "low"})
        self.assertEqual(json.loads(self.path.read_text())["theme"], "dark")
        self.assertEqual(settings.Settings({}, self.path).get("clock", "style"), "digital")  # survives restart

    def test_bad_patches_rejected_and_not_saved(self):
        s = settings.Settings({}, self.path)
        bad = [{"token": "x"}, {"actions": []}, {"theme": "neon"}, {"accent": "#ff0000"},
               {"pages": ["home"]}, {"pages": ["home", "home", "settings"]}, {"pages": ["shell", "settings"]},
               {"assistant": {"model": "haiku"}}, {"assistant": {"effort": {"opus": "ultra"}}},
               {"assistant": {"allowed": ["lock"]}}, {"usage": {"probe_minutes": 1}}, {"usage": {"claude": "yes"}},
               {"clock": {"idle_minutes": -1}}, {"location": {"name": "X", "lat": 99, "lon": 0}},
               {"location": {"name": "X", "lat": 1}}, {"markets": [{"symbol": "NV DA"}]},
               {"markets": [{"symbol": "A"}, {"symbol": "a"}]}, {"markets": [{"symbol": "A"}] * 9}, "theme", None]
        for p in bad:
            changed, err = s.apply(p)
            self.assertIsNone(changed, p)
            self.assertTrue(err, p)
        self.assertFalse(self.path.exists())

    def test_broken_file_ignored(self):
        self.path.write_text('{"theme": "neon"}')
        self.assertEqual(settings.Settings({}, self.path).get("theme"), "auto")

    def test_markets_normalised(self):
        s = settings.Settings({}, self.path)
        s.apply({"markets": [{"symbol": "aapl"}, {"symbol": "eur=x", "label": "USD/EUR"}]})
        self.assertEqual(s.get("markets"), [{"symbol": "AAPL", "label": "AAPL"}, {"symbol": "EUR=X", "label": "USD/EUR"}])


class Effort(unittest.TestCase):
    def test_effort_flag(self):
        cmd = assistant.base_cmd("claude", "opus", "sys", "xhigh")
        self.assertEqual(cmd[cmd.index("--effort") + 1], "xhigh")
        self.assertEqual(cmd[cmd.index("--model") + 1], "opus")
        self.assertIn("--tools", cmd)  # lockdown unchanged
        self.assertNotIn("--effort", assistant.base_cmd("claude", "haiku", "sys"))
        self.assertNotIn("--effort", assistant.base_cmd("claude", "opus", "sys", "bogus; rm"))

    def test_efforts_match_settings(self):
        self.assertEqual(assistant.EFFORTS, settings.EFFORTS)


class FakeMedia:
    def __init__(self):
        self.calls = []
        self.art = None

    async def command(self, op, pos=None):
        self.calls.append((op, pos))
        await asyncio.sleep(0.15)
        return True

    async def read(self):
        return {"type": "media", "app": None}


class MediaCoalesce(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fake = FakeMedia()
        self.c = media.Controller(self.fake)

    async def asyncTearDown(self):
        self.c.close()

    async def test_double_tap_next_counts_once(self):
        r = await asyncio.gather(self.c.command("next"), self.c.command("next"))
        self.assertEqual(sorted(map(str, r)), ["True", "debounced"])
        self.assertEqual(self.fake.calls, [("next", None)])

    async def test_play_pause_latest_target_wins(self):
        # iPad saw "playing" -> pause; then (optimistically paused) -> play; then -> pause again, all within one call
        r = await asyncio.gather(self.c.command("play_pause", status="playing"),
                                 self.c.command("play_pause", status="paused"),
                                 self.c.command("play_pause", status="playing"))
        self.assertEqual(r.count("coalesced"), 2)
        self.assertEqual(self.fake.calls, [("pause", None), ("pause", None)])

    async def test_seek_latest_wins(self):
        await asyncio.gather(*(self.c.command("seek", p) for p in (10, 20, 30, 40)))
        self.assertEqual(self.fake.calls, [("seek", 10), ("seek", 40)])

    async def test_runs_off_the_server_loop(self):
        t0 = time.perf_counter()
        task = asyncio.ensure_future(self.c.command("next"))
        await asyncio.sleep(0.01)  # the server loop stays free while the media call sleeps on its thread
        self.assertLess(time.perf_counter() - t0, 0.1)
        await task


def sine_wav(path, secs=1.0, rate=44100):
    t = np.arange(int(secs * rate)) / rate
    x = (np.sin(2 * np.pi * 220 * t) * 8000).astype("int16")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(x.tobytes())


class VoiceWS(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp()
        wav = Path(self.dir) / "a.wav"
        sine_wav(wav)
        os.environ["STATSPAD_VOICE_FAKE_WAV"] = str(wav)
        self.got = []

        async def inference(req):  # stands in for whisper.cpp's /inference
            form = await req.post()
            self.got.append((form["file"].file.read(), form.get("language")))
            return web.json_response({"text": " [BLANK_AUDIO] Pause the music. "})

        wapp = web.Application()
        wapp.router.add_post("/inference", inference)
        self.whisper = TestServer(wapp)
        await self.whisper.start_server()
        cfg = dict(CFG, voice={"whisper_url": "http://127.0.0.1:%d/inference" % self.whisper.port})
        # W4: voice belongs to the Statsy module and charts to Markets. Statsy stays disabled in the config (no real
        # Claude) but counts as able to run here, and Markets is turned on, so their messages aren't refused.
        self.asst = mock.patch.object(modules.BY_ID["assistant"], "needs", None)
        self.asst.start()
        self.addCleanup(self.asst.stop)
        app = server.make_app(cfg, self.dir)
        app["onboard"].state.modules["markets"] = True
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        os.environ.pop("STATSPAD_VOICE_FAKE_WAV", None)
        await self.client.close()
        await self.whisper.close()

    async def recv_until(self, ws, typ, limit=40):
        seen = []
        for _ in range(limit):
            m = await asyncio.wait_for(ws.receive_json(), 5)
            seen.append(m)
            if m["type"] == typ:
                return m, seen
        raise AssertionError("no %s in %s" % (typ, [s["type"] for s in seen]))

    async def test_voice_needs_a_signed_in_screen(self):
        ws = await self.client.ws_connect("/ws")
        await asyncio.wait_for(ws.receive_json(), 5)               # the sign-in challenge
        await ws.send_json({"type": "voice", "op": "start"})       # not an auth message: refused, then closed
        m = await asyncio.wait_for(ws.receive_json(), 5)
        self.assertEqual((m["type"], m["ok"]), ("auth", False))
        self.assertEqual(self.got, [])
        await ws.close()

    async def test_push_to_talk_round_trip(self):
        ws = await signed_in(self.client)
        await ws.send_json({"type": "voice", "op": "start"})
        m, _ = await self.recv_until(ws, "voice_state")
        self.assertEqual(m["state"], "listening")
        await self.recv_until(ws, "voice_level")
        await ws.send_json({"type": "voice", "op": "stop"})
        m, seen = await self.recv_until(ws, "voice_text")
        self.assertIn("transcribing", [s.get("state") for s in seen if s["type"] == "voice_state"])
        self.assertEqual(m["text"], "Pause the music.")
        self.assertEqual(m["audio_s"], 1.0)
        audio, lang = self.got[0]
        self.assertEqual(lang, "en")
        with wave.open(__import__("io").BytesIO(audio)) as w:  # resampled to 16 kHz mono for whisper
            self.assertEqual((w.getframerate(), w.getnchannels()), (16000, 1))
        # the spoken text goes on to the assistant (off in this config, so it reports why)
        m, _ = await self.recv_until(ws, "chat_done")
        self.assertIn("off", m["entry"]["error"])
        await ws.close()

    async def test_settings_over_ws(self):
        ws = await signed_in(self.client)
        await ws.send_json({"type": "settings", "patch": {"accent": "teal"}})
        m, _ = await self.recv_until(ws, "settings")
        self.assertEqual(m["value"]["accent"], "teal")
        await ws.send_json({"type": "settings", "patch": {"token": "mine"}})
        m, _ = await self.recv_until(ws, "settings")
        self.assertIn("unknown setting", m["error"])
        await ws.close()
        ws = await signed_in(self.client)  # new clients get the saved settings in hello
        m, _ = await self.recv_until(ws, "hello")
        self.assertEqual(m["settings"]["accent"], "teal")
        self.assertIn("xhigh", m["options"]["efforts"])
        await ws.close()

    async def test_chart_only_for_configured_symbols(self):
        ws = await signed_in(self.client)
        await ws.send_json({"type": "chart", "symbol": "NVDA", "range": "1M"})
        m, _ = await self.recv_until(ws, "chart")
        self.assertEqual(m["error"], "unknown symbol or range")
        await ws.close()


class VoiceText(unittest.TestCase):
    def test_clean_text(self):
        self.assertEqual(voice.clean_text(" [BLANK_AUDIO] "), "")
        self.assertEqual(voice.clean_text("(music) Thank you."), "")
        self.assertEqual(voice.clean_text(" Add milk  to my list. "), "Add milk to my list.")

    def test_level(self):
        self.assertEqual(voice.level_of(np.zeros(800, dtype="int16")), 0.0)
        loud = (np.sin(np.arange(800) / 3.0) * 20000).astype("int16")
        self.assertGreater(voice.level_of(loud), 0.8)


class ChartParse(unittest.TestCase):
    def test_series_and_geocode(self):
        d = {"chart": {"result": [{"meta": {"symbol": "NVDA", "currency": "USD", "regularMarketPrice": 3,
                                            "fiftyTwoWeekHigh": 9, "fiftyTwoWeekLow": 1},
                                   "timestamp": list(range(400)),
                                   "indicators": {"quote": [{"close": [None] + [float(i) for i in range(399)]}]}}]}}
        s = feeds.parse_series(d)
        self.assertLessEqual(len(s["points"]), 161)
        self.assertEqual((s["lo"], s["hi"], s["last"], s["year_hi"]), (0.0, 398.0, 398.0, 9))
        g = feeds.parse_geocode({"results": [{"name": "Lyon", "admin1": "Auvergne-Rhone-Alpes", "country": "France",
                                              "latitude": 45.76401, "longitude": 4.83567}]})
        self.assertEqual(g, [{"name": "Lyon", "place": "Lyon, Auvergne-Rhone-Alpes, France", "lat": 45.764, "lon": 4.8357}])
        self.assertEqual(set(feeds.RANGES), {"1D", "5D", "1M", "6M", "1Y"})


if __name__ == "__main__":
    unittest.main()
