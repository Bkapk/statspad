# SPDX-License-Identifier: AGPL-3.0-or-later
"""v2.6 tests: the assistant's live context, the Claude / ChatGPT (Codex CLI) engine switch and its locked-down
command line, spoken replies (speakable text, the /tts endpoint with Range for iOS), the voice activity detector on
synthetic audio, and the conversation-mode loop over the WebSocket.
Everything runs on stand-ins: no model, microphone, speaker or speech engine is used.
Run: .venv\\Scripts\\python -m unittest -v tests.test_v6"""
import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from aiohttp.test_utils import TestClient, TestServer

from statspad import assistant
from statspad import server
from statspad import settings
from statspad import tts
from statspad import voice
from tests.helpers import signed_in

CFG = {"lhm_url": "", "nvml": False, "actions": [
    {"id": "mute", "label": "Mute", "group": "Media", "icon": "mute", "type": "hotkey", "keys": "ctrl+m"}],
    "location": None, "markets": [], "usage": False, "media": False, "battery": False, "pc": False,
    "assistant": {"enabled": True, "actions": ["mute"], "claude_path": "claude.exe"},
    "tts": {"enabled": False}}

RNG = np.random.default_rng(7)


def noise(s, amp=60):
    return RNG.normal(0, amp, int(voice.RATE * s)).astype("int16")


def speech(s, amp=6000):
    """A wobbling 220 Hz tone with room noise: loud enough to be 'speech' for an energy VAD."""
    t = np.arange(int(voice.RATE * s)) / float(voice.RATE)
    return (amp * np.sin(2 * np.pi * 220 * t) * (1 + 0.3 * np.sin(2 * np.pi * 4 * t))).astype("int16") + noise(s)


def segment(x, chunk=1600, **kw):
    s, out = voice.Segmenter(**kw), []
    for i in range(0, len(x), chunk):
        out += s.feed(x[i:i + chunk])
    return s, [round(len(u) / float(voice.RATE), 2) for u in out]


def wav_bytes(x, rate=voice.RATE):
    return voice.to_wav(x, rate)


class Vad(unittest.TestCase):
    def test_two_utterances_cough_dropped_short_pause_kept(self):
        x = np.concatenate([noise(1), speech(1.2), noise(1.5), speech(0.1), noise(1.5),
                            speech(2), noise(0.3), speech(0.5), noise(1.5)])
        _, lens = segment(x)
        self.assertEqual(len(lens), 2, lens)
        self.assertTrue(1.2 <= lens[0] <= 2.0, lens)        # speech + preroll + a little tail
        self.assertTrue(2.8 <= lens[1] <= 3.6, lens)        # the 0.3 s pause did not split it

    def test_silence_and_steady_room_noise_are_not_speech(self):
        self.assertEqual(segment(np.zeros(voice.RATE * 5, dtype="int16"))[1], [])
        s, lens = segment(noise(8, amp=400))                 # a loud fan, about -38 dBFS
        self.assertEqual(lens, [])
        self.assertGreater(s.floor, -45)                     # the floor followed the room up

    def test_long_speech_is_cut_at_max(self):
        _, lens = segment(np.concatenate([noise(0.5), speech(7), noise(1.5)]), max_s=3)
        self.assertGreaterEqual(len(lens), 2)
        self.assertLessEqual(max(lens), 3.05)

    def test_chunk_size_does_not_matter(self):
        x = np.concatenate([noise(1), speech(1), noise(1.2), speech(1), noise(1.2)])
        self.assertEqual(len(segment(x, chunk=160)[1]), len(segment(x, chunk=4800)[1]))

    def test_voice_continuous_mode_with_a_test_file(self):
        d = tempfile.mkdtemp()
        p = Path(d) / "talk.wav"
        p.write_bytes(wav_bytes(np.concatenate([noise(0.6), speech(1), noise(1.2), speech(0.8), noise(0.3)])))
        with mock.patch.dict(os.environ, {"STATSPAD_VOICE_FAKE_WAV": str(p)}):
            v = voice.Voice({})
        self.assertIsNone(v.start(continuous=True))
        got = [v.next_utterance(), v.next_utterance(), v.next_utterance()]
        self.assertEqual([u is not None for u in got], [True, True, False])
        v.pause()
        v._feed(speech(1), voice.RATE)                       # the deck talking: ignored while paused
        v._feed(np.zeros(voice.RATE, dtype="int16"), voice.RATE)
        self.assertIsNone(v.next_utterance())
        v.resume()
        self.assertFalse(v.paused)
        v.cancel()
        self.assertEqual((v.state, v.continuous), ("idle", False))


class Speakable(unittest.TestCase):
    def test_cleans_text_for_a_voice(self):
        t = tts.speakable("**It's -8°C** and 40% rain 🌧. See https://x.y/z\n[[run:mute]]")
        self.assertEqual(t, "It's minus 8 degrees and 40 percent rain . See a link")
        self.assertNotIn("[[", tts.speakable("Done [[todo:milk]]"))
        self.assertEqual(tts.speakable("range 5-8"), "range 5-8")

    def test_long_text_cut_at_a_sentence(self):
        t = tts.speakable("This is a sentence. " * 60)
        self.assertLessEqual(len(t), tts.MAX_CHARS)
        self.assertTrue(t.endswith("."))

    def test_off_engine_gives_none(self):
        e = tts.TTS({"tts": {"enabled": False}}, tempfile.mkdtemp())
        self.assertIsNone(e.synth("hello"))
        self.assertFalse(e.status()["ready"])


class Engines(unittest.TestCase):
    def test_codex_command_is_locked_down(self):
        cmd = assistant.codex_cmd("codex.exe", "gpt-6.2-sol", "low", Path("C:/x/instr.md"), "C:/x/empty")
        for flag in ("exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[cmd.index("-s") + 1], "read-only")
        self.assertIn('approval_policy="never"', cmd)
        self.assertIn('web_search="disabled"', cmd)
        self.assertIn('model_reasoning_effort="low"', cmd)
        self.assertIn("model_instructions_file='C:/x/instr.md'", cmd)
        disabled = [cmd[i + 1] for i, c in enumerate(cmd) if c == "--disable"]
        for f in ("shell_tool", "code_mode_host"):
            self.assertIn(f, disabled)
        self.assertEqual(cmd[-1], "-")                        # prompt on stdin, never on the command line

    def test_only_offered_models_and_never_astra(self):
        for bad in ("gpt-6-astra", "gpt-6.2-astra", "gpt-4o", "", None):
            self.assertRaises(ValueError, assistant.codex_cmd, "codex.exe", bad, "low", "i.md", ".")
        self.assertFalse(any("astra" in m for m in assistant.CODEX_MODELS + settings.CODEX_MODELS))

    def test_find_codex_never_picks_a_script_shim(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": tempfile.mkdtemp()}), \
                mock.patch.object(assistant.shutil, "which", lambda n: "C:/npm/codex.cmd"):
            self.assertIsNone(assistant.find_codex(None))

    def test_child_env_drops_api_keys(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-x", "ANTHROPIC_API_KEY": "sk-y"}):
            env = assistant.child_env()
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("ANTHROPIC_API_KEY", env)

    def test_settings_engine_keys(self):
        ok = settings.validate_patch({"assistant": {"engine": "codex", "codex_model": "gpt-6.1-terra", "out": "pc",
                                                    "effort": {"codex": "medium"}},
                                      "voice": {"captions": True, "idle_minutes": 5}})
        self.assertEqual(ok["assistant"]["engine"], "codex")
        self.assertEqual(ok["voice"], {"captions": True, "idle_minutes": 5})
        for bad in ({"assistant": {"engine": "gpt"}}, {"assistant": {"codex_model": "gpt-6-astra"}},
                    {"assistant": {"out": "both"}}, {"assistant": {"effort": {"codex": "max"}}},
                    {"voice": {"idle_minutes": 0}}, {"voice": {"captions": "yes"}}):
            self.assertRaises(ValueError, settings.validate_patch, bad)


class EngineAsk(unittest.IsolatedAsyncioTestCase):
    async def run_ask(self, engine, events):
        a = assistant.Assistant({"assistant": {"actions": ["mute"]}}, tempfile.mkdtemp())
        a.exe, a.codex = "claude.exe", "codex.exe"
        seen = {}

        async def fake_run(cmd, stdin_text, on_event):
            seen["cmd"], seen["stdin"] = cmd, stdin_text
            for ev in events:
                await on_event(ev)
            return True, None
        a.run_cli = fake_run
        ran = []

        async def marker(k, v):
            ran.append((k, v))
            return {"kind": k, "label": v, "ok": True}

        async def noop(*x):
            pass
        entry = await a.ask("what's playing", {"mute": {"label": "Mute"}}, "As of: now\nNow playing: Song",
                            noop, lambda ev: None, marker, engine=engine, codex_model="gpt-6.1-terra",
                            effort="medium", spoken=True)
        return a, seen, entry, ran

    async def test_codex_engine(self):
        a, seen, entry, ran = await self.run_ask("codex", [
            {"type": "thread.started"}, {"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Song is playing.\n[[run:mute]]"}},
            {"type": "turn.completed", "usage": {}}])
        self.assertEqual(Path(seen["cmd"][0]).name, "codex.exe")
        self.assertIn("gpt-6.1-terra", seen["cmd"])
        self.assertIn('model_reasoning_effort="medium"', seen["cmd"])
        instr = (a.cwd / "codex-instructions.md").read_text(encoding="utf-8")
        self.assertIn("Now playing: Song", instr)             # live context goes in the instructions
        self.assertIn("read aloud", instr)                    # spoken style
        self.assertEqual((entry["text"], entry["engine"]), ("Song is playing.", "codex"))
        self.assertEqual(ran, [("run", "mute")])

    async def test_markers_only_from_a_cli_final_answer(self):
        """Exit 0 is not an answer. Claude needs its result object (subtype success, is_error
        false) and Codex its completed turn; partial or streamed text never runs a marker."""
        msg = {"type": "item.completed", "item": {"type": "agent_message", "text": "Muting.\n[[run:mute]]"}}
        delta = {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": "Muting.\n[[run:mute]]"}}}
        cases = {"codex": [[msg], [{"type": "thread.started"}], [msg, {"type": "turn.failed", "error": {}}]],
                 "claude": [[delta], [{"type": "assistant", "message": {"content": [
                     {"type": "text", "text": "Muting.\n[[run:mute]]"}]}}],
                     [delta, {"type": "result", "subtype": "error_during_execution", "is_error": True}],
                     [delta, {"type": "result", "subtype": "success", "is_error": False}]]}
        for engine, runs in cases.items():
            for events in runs:
                with self.subTest(engine=engine, events=[e["type"] for e in events]):
                    _, _, entry, ran = await self.run_ask(engine, events)
                    self.assertEqual(ran, [])
                    self.assertEqual(entry["done"], [])
                    self.assertTrue(entry["error"])
        _, _, entry, ran = await self.run_ask("claude", [delta, {"type": "result", "subtype": "success",
                                                                 "is_error": False, "result": "Done.\n[[run:mute]]"}])
        self.assertEqual((entry["text"], ran), ("Done.", [("run", "mute")]))     # the result object's text only

    def cli_msg(text):
        return {"type": "item.completed", "item": {"type": "agent_message", "text": text}}

    def cli_result(text):
        return {"type": "result", "subtype": "success", "is_error": False, "result": text}

    START, DONE_ = {"type": "turn.started"}, {"type": "turn.completed", "usage": {}}
    MARKED = "Muting.\n[[run:mute]]"
    DELTA = {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": "more"}}}
    # one way only. After the final event (Claude's result, Codex's turn.completed) anything
    # more, and a second Codex turn, makes the whole reply unclean: an error, nothing shown, no marker.
    ORDER = [
        ("codex", "a message after the completed turn", [START, cli_msg("OK"), DONE_, cli_msg(MARKED)], False),
        ("codex", "a new turn that never completes", [START, cli_msg("OK"), DONE_, START, cli_msg(MARKED)], False),
        ("codex", "a second turn inside the run", [START, cli_msg("OK"), START, cli_msg(MARKED), DONE_], False),
        ("codex", "a message before any turn", [cli_msg(MARKED), START, cli_msg("OK"), DONE_], False),
        ("codex", "a second completion", [START, cli_msg(MARKED), DONE_, DONE_], False),
        ("claude", "a second result", [cli_result("OK"), cli_result(MARKED)], False),
        ("claude", "a delta after the result", [cli_result(MARKED), DELTA], False),
        ("codex", "one clean turn", [{"type": "thread.started"}, START, cli_msg("Thinking."), cli_msg(MARKED), DONE_],
         True),
        ("claude", "one clean result", [DELTA, cli_result(MARKED)], True),
    ]

    async def test_nothing_may_follow_the_final_event(self):
        for engine, name, events, clean in self.ORDER:
            with self.subTest(engine=engine, case=name):
                _, _, entry, ran = await self.run_ask(engine, events)
                if clean:
                    self.assertIsNone(entry["error"])
                    self.assertEqual((entry["text"], ran), ("Muting.", [("run", "mute")]))
                else:
                    self.assertEqual(ran, [], "an event after the final one ran a marker")
                    self.assertEqual(entry["done"], [])
                    self.assertEqual(entry["text"], "")
                    self.assertIn("wasn't clean, so nothing was done", entry["error"])

    async def test_codex_failure_is_reported(self):
        _, _, entry, _ = await self.run_ask("codex", [{"type": "turn.failed", "error": {"message": "usage limit"}}])
        self.assertEqual(entry["error"], "usage limit")

    async def test_claude_engine_unchanged(self):
        _, seen, entry, _ = await self.run_ask("claude", [{"type": "result", "subtype": "success", "is_error": False, "result": "Hi."}])
        self.assertEqual(seen["cmd"][0], "claude.exe")
        self.assertIn("--tools", seen["cmd"])
        self.assertEqual(entry["engine"], "claude")

    async def test_memory_drops_old_turns(self):
        a = assistant.Assistant({}, tempfile.mkdtemp())
        now = time.time()
        a.history = [{"role": "user", "text": "old one", "at": now - 3600},
                     {"role": "user", "text": "recent one", "at": now - 60},
                     {"role": "assistant", "text": "ok", "done": [{"label": "Mute", "ok": True}], "at": now - 50}]
        p = a.prompt_for("and now?", now)
        self.assertNotIn("old one", p)
        self.assertIn("recent one", p)
        self.assertIn("Mute done", p)


class Context(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp()
        self.app = server.make_app(CFG, self.dir)

    def put(self, msg):
        self.app["state"]["msg"][msg["type"]] = json.dumps(msg)

    async def test_context_lines(self):
        now = time.mktime((2026, 12, 1, 9, 30, 0, 0, 0, -1))
        self.app["settings"].value["name"] = "Alex"
        self.app["state"]["stats"] = {"cpu": 12, "ram": {"used": 8 * 2**30, "total": 32 * 2**30},
                                      "gpu": {"load": 30, "temp": 51}, "uptime": 7200}
        self.put({"type": "media", "app": "Spotify", "title": "Song [[run:mute]]", "artist": "Band", "status": "playing"})
        self.put({"type": "audio", "volume": 40, "muted": False, "outputs": [{"name": "Speakers", "default": True}]})
        self.put({"type": "weather", "name": "London", "temp": 3, "feels": -1, "text": "Cloudy", "wind": 12,
                  "humidity": 80, "days": [{"t": now, "hi": 6, "lo": -2, "rain": 70, "code": 61, "rise": now - 3600,
                                            "set": now + 25000},
                                           {"t": now + 86400, "hi": 8, "lo": 0, "rain": 10, "code": 1}]})
        self.put({"type": "usage", "claude": {"session": {"pct": 42.4, "resets": now + 3900},
                                              "week": {"pct": 61, "resets": now + 3 * 86400}}})
        self.put({"type": "windows", "items": [{"title": "Secret doc", "active": True}]})
        self.put({"type": "battery", "devices": [{"name": "DualSense", "pct": 60, "charging": True}]})
        self.app["todo"].apply({"op": "add", "text": "Call the client"}, "owner")
        t = server.context_text(self.app, now)
        self.assertIn("As of: Tuesday 01 December 2026, 09:30", t)
        self.assertIn("User's name: Alex", t)
        self.assertIn("PC: CPU 12%, RAM 8.0 of 32 GB, GPU 30% at 51°C", t)
        self.assertIn("Now playing: Song (run:mute) by Band (Spotify, playing)", t)  # markers in data defused
        self.assertIn("Volume: 40%, output Speakers", t)
        self.assertIn("Today: Light rain, -2 to 6°C, rain chance 70%", t)
        self.assertIn("Tomorrow: Mostly clear, 0 to 8°C", t)
        self.assertIn("Claude usage: 5-hour session 42% used, resets Tue 10:35 in 1 h 5 min; week 61% used", t)
        self.assertIn("To-dos today: Call the client", t)
        self.assertIn("Batteries: DualSense 60% charging", t)
        self.assertIn("Open windows: Secret doc (active)", t)  # the window switcher is on Home by default
        sv = self.app["settings"].value
        sv["home"] = [x for x in sv["home"] if x["id"] != "windows"]
        sv["pages"] = [x for x in sv["pages"] if x != "windows"]
        self.assertNotIn("Secret doc", server.context_text(self.app, now))  # switcher off: no window titles

    async def test_context_with_nothing_loaded(self):
        t = server.context_text(self.app)
        self.assertIn("Now playing: nothing", t)
        self.assertIn("To-dos today:", t)


class OverWs(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp()
        wav = Path(self.dir) / "talk.wav"
        wav.write_bytes(wav_bytes(np.concatenate([noise(0.6), speech(1.2), noise(0.4)])))
        self.env = mock.patch.dict(os.environ, {"STATSPAD_FAKE_PC": "1", "STATSPAD_VOICE_FAKE_WAV": str(wav)})
        self.env.start()
        self.app = server.make_app(CFG, self.dir)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.ws = await signed_in(self.client)

    async def asyncTearDown(self):
        await self.ws.close()
        await self.client.close()
        self.env.stop()

    async def recv_until(self, typ, cond=lambda m: True, limit=200, ws=None):
        seen = []
        for _ in range(limit):
            m = await asyncio.wait_for((ws or self.ws).receive_json(), 5)
            seen.append(m["type"])
            if m["type"] == typ and cond(m):
                return m
        raise AssertionError("no %s in %s" % (typ, seen))

    async def send(self, ws=None, **m):
        await (ws or self.ws).send_json(m)

    async def test_tts_endpoint(self):
        clip = wav_bytes(noise(0.5))
        cid = server.store_clip(self.app, clip)
        r = await self.client.get("/tts?id=" + cid)
        self.assertEqual(r.status, 401)
        r = await self.client.get("/tts?t=" + self.ws.ticket + "&id=nope")
        self.assertEqual(r.status, 404)
        r = await self.client.get("/tts?t=" + self.ws.ticket + "&id=" + cid)
        self.assertEqual((r.status, r.headers["Content-Type"], r.headers["Accept-Ranges"]), (200, "audio/wav", "bytes"))
        self.assertEqual(await r.read(), clip)
        r = await self.client.get("/tts?t=" + self.ws.ticket + "&id=" + cid, headers={"Range": "bytes=0-1"})  # what iOS asks first
        self.assertEqual((r.status, await r.read()), (206, clip[:2]))
        self.assertEqual(r.headers["Content-Range"], "bytes 0-1/%d" % len(clip))
        r = await self.client.get("/tts?t=" + self.ws.ticket + "&id=" + cid, headers={"Range": "bytes=100-"})
        self.assertEqual(await r.read(), clip[100:])
        r = await self.client.get("/tts?t=" + self.ws.ticket + "&id=" + cid, headers={"Range": "bytes=-10"})
        self.assertEqual(await r.read(), clip[-10:])
        r = await self.client.get("/tts?t=" + self.ws.ticket + "&id=" + cid, headers={"Range": "bytes=999999-"})
        self.assertEqual(r.status, 416)
        r = await self.client.get("/tts?t=" + self.ws.ticket + "&id=silence")  # unlock clip for the first tap
        self.assertEqual(r.status, 200)

    async def test_clips_are_capped(self):
        ids = [server.store_clip(self.app, b"x") for _ in range(10)]
        self.assertEqual(set(self.app["clips"]), set(ids[-server.CLIPS_KEEP:]) | {"silence"})

    async def test_spoken_reply_goes_to_the_ipad_as_a_clip(self):
        clip = wav_bytes(noise(0.5))
        with mock.patch.object(self.app["tts"], "synth", lambda t: (clip, 0.5, "Piper · Lessac", 70)):
            await self.send(type="conv", op="test")
            m = await self.recv_until("say")
        self.assertEqual((m["dur"], m["voice"]), (0.5, "Piper · Lessac"))
        self.assertIn("how my replies will sound", m["text"])  # for the iPad's own voice if the clip won't play
        r = await self.client.get("/tts?t=" + self.ws.ticket + "&id=" + m["id"])
        self.assertEqual(await r.read(), clip)

    async def test_spoken_reply_falls_back_to_ipad_voice(self):
        with mock.patch.object(self.app["tts"], "synth", lambda t: None):
            await self.send(type="conv", op="test")
            m = await self.recv_until("say")
        self.assertTrue(m["fallback"])
        self.assertIn("how my replies will sound", m["text"])

    async def test_interrupt_without_conversation_stops_pc_speakers(self):
        with mock.patch.object(self.app["tts"], "stop_pc") as stop:
            await self.send(type="conv", op="interrupt")
            for _ in range(50):
                if stop.called:
                    break
                await asyncio.sleep(0.02)
        self.assertTrue(stop.called)

    async def test_conv_needs_a_signed_in_screen(self):
        ws = await self.client.ws_connect("/ws")
        await asyncio.wait_for(ws.receive_json(), 5)               # the sign-in challenge
        await ws.send_json({"type": "conv", "op": "start"})
        m = await asyncio.wait_for(ws.receive_json(), 5)
        self.assertEqual((m["type"], m["ok"]), ("auth", False))
        await ws.close()
        self.assertIsNone(self.app["talk"]["conv"])

    async def test_conversation_turn_interrupt_and_stop(self):
        heard, asked = [], []
        self.app["voice"].transcribe = lambda pcm, lang="en": (heard.append(len(pcm)) or "what's playing", "fake", 5)

        async def fake_ask(text, *a, **kw):
            asked.append((text, kw.get("spoken"), kw.get("engine")))
            return {"role": "assistant", "text": "Nothing is playing.", "done": [], "error": None}
        self.app["assistant"].ask = fake_ask
        self.app["assistant"].exe = "claude.exe"
        clip = wav_bytes(noise(0.3))
        with mock.patch.object(self.app["tts"], "synth", lambda t: (clip, 0.3, "Piper · Lessac", 50)):
            await self.send(type="conv", op="start")
            await self.recv_until("conv", lambda m: m["phase"] == "listening")
            await self.recv_until("conv", lambda m: m["phase"] == "thinking" and m["heard"] == "what's playing")
            sp = await self.recv_until("conv", lambda m: m["phase"] == "speaking")
            self.assertEqual(sp["reply"], "Nothing is playing.")
            say = await self.recv_until("say")
            await self.send(type="conv", op="spoken", id=say["id"])
            back = await self.recv_until("conv", lambda m: m["phase"] == "listening")
        self.assertEqual(back["turns"], 1)
        self.assertEqual(len(heard), 1)                       # only the detected utterance went to the engine
        self.assertEqual(asked, [("what's playing", True, "claude")])
        await self.send(type="conv", op="stop")
        off = await self.recv_until("conv", lambda m: not m["on"])
        self.assertEqual(off["reason"], "stopped")
        self.assertIsNone(self.app["talk"]["conv"])
        self.assertEqual(self.app["voice"].state, "idle")

    async def test_conversation_ends_when_idle_and_on_disconnect(self):
        # before the start: the file's speech can be heard at once, and then it must count as noise (not reach a
        # real speech engine, which a CI runner doesn't have)
        self.app["voice"].transcribe = lambda pcm, lang="en": ("", "fake", 5)
        await self.send(type="conv", op="start")
        await self.recv_until("conv", lambda m: m["phase"] == "listening")
        await self.recv_until("conv", lambda m: m["phase"] == "transcribing")
        await self.recv_until("conv", lambda m: m["phase"] == "listening")
        self.app["voice"].heard = time.monotonic() - 3600
        off = await self.recv_until("conv", lambda m: not m["on"])
        self.assertEqual(off["reason"], "idle")
        await self.send(type="conv", op="start")
        await self.recv_until("conv", lambda m: m["on"])
        other = await signed_in(self.client)
        await self.ws.close()
        off = await self.recv_until("conv", lambda m: not m["on"], ws=other)
        self.assertIn(off["reason"], ("stopped", "disconnected"))
        await other.close()

    async def test_hold_to_talk_refused_during_conversation(self):
        self.app["voice"].transcribe = lambda pcm, lang="en": ("", "fake", 5)  # no real speech engine: stays on
        await self.send(type="conv", op="start")
        await self.recv_until("conv", lambda m: m["on"])
        await self.send(type="voice", op="start")
        m = await self.recv_until("voice_state", lambda m: m.get("error"))
        self.assertIn("conversation", m["error"])
        await self.send(type="conv", op="stop")
        await self.recv_until("conv", lambda m: not m["on"])

    async def test_hello_lists_engines(self):
        h = server.hello(self.app)
        self.assertEqual(h["options"]["engines"], ["claude", "codex"])
        self.assertNotIn("gpt-6-astra", h["options"]["codex_models"])
        self.assertIn("tts", h)


if __name__ == "__main__":
    unittest.main()
