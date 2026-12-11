# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression tests for the launch-fixes hardening: a damaged file is never overwritten, writes reach the disk before
they replace the old file, one bad message or setting costs only itself, Statsy's CLI never outlives its question.
Run: .venv\\Scripts\\python -m unittest -v tests.test_hardening"""
import asyncio
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from statspad import assistant, modules, onboard, pairing, ports, server, settings, shell, todo, updates
from tests.helpers import signed_in
from tests.test_setup import MemSecrets
from tests.test_updates import FakeTray


class Shell(unittest.IsolatedAsyncioTestCase):
    async def test_graceful_schedules_the_exit_even_when_stdout_is_a_dead_pipe(self):
        app, threads, loop = mock.Mock(on_startup=[]), [], mock.Mock()
        tray = FakeTray()
        self.addCleanup(tray.close)
        with tray.env():
            shell.attach(app, 8790)
        with mock.patch.object(shell.threading, "Thread", side_effect=lambda **kw: threads.append(kw) or mock.Mock()), \
                mock.patch("asyncio.get_running_loop", return_value=loop):
            await app.on_startup[0](app)
        with mock.patch("builtins.print", side_effect=BrokenPipeError):
            threads[0]["args"][0]()                               # graceful(), as the stdin watcher calls it
        loop.call_soon_threadsafe.assert_called_once()


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_a_damaged_pairing_file_stops_the_server_and_is_left_alone(self):
        f = self.dir / "pairing.json"
        for bad in (b"{not json", b"[1, 2]"):
            with self.subTest(bad=bad):
                f.write_bytes(bad)
                with self.assertRaises(pairing.KeysUnreadable) as e:
                    pairing.Pairing(self.dir, MemSecrets(self.dir))
                self.assertIn("pairing.json", str(e.exception))
                self.assertIn("delete it and pair the screens again", str(e.exception))
                self.assertEqual(f.read_bytes(), bad, "never overwritten with a new device")
        for empty in (b"", b" \n"):                                # what 0.9.1's unsynced save left after a power cut
            with self.subTest(empty=empty):
                f.write_bytes(empty)
                self.assertTrue(pairing.Pairing(self.dir, MemSecrets(self.dir)).device["id"])
        f.unlink()
        self.assertTrue(pairing.Pairing(self.dir, MemSecrets(self.dir)).device["id"], "no file: a fresh start")

    def test_every_atomic_writer_syncs_before_it_replaces(self):
        cfg = self.dir / "config.json"
        cfg.write_text(json.dumps({"port": 8791, "actions": []}), encoding="utf-8")
        with mock.patch("os.fsync", wraps=os.fsync) as sync:
            for name, run in (
                    ("ports.save", lambda: ports.save(cfg, 8792)),
                    ("ports.forget", lambda: ports.forget(cfg)),
                    ("write_actions", lambda: onboard.write_actions(cfg, {}, [])),
                    ("settings", lambda: settings.Settings({}, self.dir / "settings.json").apply({"theme": "dark"})),
                    ("todo", lambda: todo.Todo(self.dir / "todo.json").save()),
                    ("setup state", lambda: onboard.State(self.dir).save()),
                    ("pairing", lambda: pairing.Pairing(self.dir, MemSecrets(self.dir)).save())):
                before = sync.call_count
                run()
                self.assertGreater(sync.call_count, before, name)

    def test_a_damaged_config_exits_with_one_line_naming_the_file(self):
        cfg = self.dir / "config.json"
        cfg.write_text("{oops", encoding="utf-8")
        with mock.patch.dict(os.environ, {"STATSPAD_CONFIG": str(cfg)}):
            with self.assertRaises(SystemExit) as e:
                server.load_config()
            self.assertIn(str(cfg), str(e.exception))
            self.assertNotIn(".bak", str(e.exception))
            (self.dir / "config.json.bak-macros").write_text("{}", encoding="utf-8")
            with self.assertRaises(SystemExit) as e:
                server.load_config()
            self.assertIn("config.json.bak-macros", str(e.exception))

    def test_one_bad_setting_drops_only_itself(self):
        f = self.dir / "settings.json"
        f.write_text(json.dumps({"theme": "dark", "density": "enormous", "bogus": 1}), encoding="utf-8")
        with mock.patch("builtins.print"):
            s = settings.Settings({}, f)
        self.assertEqual(s.saved, {"theme": "dark"})
        s.apply({"accent": s.get("accent")})
        self.assertEqual(json.loads(f.read_text(encoding="utf-8"))["theme"], "dark", "kept when the next change saves")

    def test_a_todo_file_that_is_not_a_list_of_items_starts_empty(self):
        f = self.dir / "todo.json"
        for body in ("[1]", "\"x\"", "null", json.dumps({"items": [1, "a", {"id": "i1", "text": "ok"}]})):
            with self.subTest(body=body):
                f.write_text(body, encoding="utf-8")
                t = todo.Todo(f)
                self.assertTrue(all(isinstance(i, dict) for i in t.data["items"]))


class Statsy(unittest.IsolatedAsyncioTestCase):
    def make(self):
        return assistant.Assistant({}, tempfile.mkdtemp())

    async def test_a_second_question_while_busy_is_refused_and_started_nothing(self):
        a = self.make()
        a.busy = True
        with mock.patch.object(a, "run_cli") as run:
            entry = await a.ask("hi", {}, "", mock.AsyncMock(), lambda ev: None, mock.AsyncMock())
        self.assertIn("busy", entry["error"])
        run.assert_not_called()
        self.assertEqual(a.history, [])

    async def test_a_probe_holds_busy_and_never_replaces_a_running_questions_process(self):
        a = self.make()
        a.exe = "claude"
        seen = []

        async def run_cli(cmd, text, on_event):
            seen.append(a.busy)
            return True, None
        with mock.patch.object(a, "run_cli", run_cli):
            await a.probe(lambda ev: None)
            self.assertEqual((seen, a.busy), ([True], False))
            a.busy = True                                          # a question is running
            self.assertFalse(await a.probe(lambda ev: None))
            self.assertEqual(seen, [True], "the probe didn't start")

    async def test_cancelling_a_question_kills_the_cli(self):
        a = self.make()
        task = asyncio.ensure_future(a.run_cli([sys.executable, "-c", "import time; time.sleep(60)"], "", mock.AsyncMock()))
        for _ in range(100):
            if a.proc is not None:
                break
            await asyncio.sleep(0.05)
        proc = a.proc
        self.assertIsNotNone(proc)
        await asyncio.sleep(0.5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(proc.wait(), 10)
        self.assertIsNotNone(proc.returncode)
        self.assertIsNone(a.proc)


class Hello(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"app": "statspad", "id": "dev-1"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class SingleInstance(unittest.TestCase):
    def test_a_live_server_of_this_data_folder_is_found_and_nothing_else_is(self):
        httpd = http.server.HTTPServer(("127.0.0.1", 0), Hello)
        self.addCleanup(httpd.server_close)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        port, data = httpd.server_address[1], tempfile.mkdtemp()
        self.assertIsNone(server.already_running(data), "no runtime.json")
        (Path(data) / ports.RUNTIME).write_text(json.dumps({"port": port, "pid": 4242, "id": "dev-1"}), encoding="utf-8")
        with mock.patch.object(server.psutil, "pid_exists", return_value=True), \
                mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9"}):
            self.assertEqual(server.already_running(data)["port"], port, "a proxy setting doesn't hide it")
            (Path(data) / ports.RUNTIME).write_text(json.dumps({"port": port, "pid": 4242, "id": "other"}), encoding="utf-8")
            self.assertIsNone(server.already_running(data), "another device id answers: not ours")
            (Path(data) / ports.RUNTIME).write_text(json.dumps({"port": port, "pid": os.getpid(), "id": "dev-1"}),
                                                    encoding="utf-8")
            self.assertIsNone(server.already_running(data), "this very process")
        (Path(data) / ports.RUNTIME).write_text(json.dumps({"port": port, "pid": 4242, "id": "dev-1"}), encoding="utf-8")
        with mock.patch.object(server.psutil, "pid_exists", return_value=False):
            self.assertIsNone(server.already_running(data), "its process has ended")

    def test_the_tray_stops_its_own_orphan(self):
        import subprocess
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(p.kill)
        server.stop_old({"pid": p.pid, "port": 8790})
        self.assertIsNotNone(p.poll())
        server.stop_old({"pid": p.pid, "port": 8790})              # already gone: fine


CFG = {"lhm_url": "", "location": None, "markets": [], "usage": False, "media": False, "pc": False, "battery": False,
       "assistant": {"enabled": False, "actions": []}, "actions": []}


class Running(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(mock.patch.dict(os.environ, {"STATSPAD_FAKE_PC": "1"}))
        self.data = tempfile.mkdtemp()
        (Path(self.data) / "setup.json").write_text(json.dumps({"done": True, "modules": {
            m: m == "todos" for m in modules.IDS}}), encoding="utf-8")
        self.app = server.make_app(json.loads(json.dumps(CFG)), self.data, secret_store=MemSecrets(self.data))

    async def test_one_failing_message_gets_an_error_and_the_socket_stays_open(self):
        client = TestClient(TestServer(self.app, host="127.0.0.1"))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        ws = await signed_in(client)
        real = server.handle

        async def handle(app, w, msg):
            if msg.get("type") == "boom":
                raise RuntimeError("x")
            return await real(app, w, msg)
        with mock.patch.object(server, "handle", handle), mock.patch("builtins.print"):
            while (await ws.receive_json(timeout=5)).get("type") != "todo":
                pass                                               # the replay after sign-in
            await ws.send_json({"type": "boom"})
            m = await ws.receive_json(timeout=5)
            self.assertEqual((m["type"], m["ok"], m["error"]), ("result", False, "That didn't work on the PC"))
            await ws.send_json({"type": "ping", "t": 1})
            self.assertEqual((await ws.receive_json(timeout=5))["type"], "pong")

    async def test_the_pc_mic_tags_a_conversation_question_as_the_pc(self):
        got = []

        async def ask(text, actions, context, on_text, on_usage, run_marker, **kw):
            await run_marker("todo", "x")
            return {"role": "assistant", "text": "ok", "done": []}

        async def run_marker(app, kind, value, may_run=True, by="pc"):
            got.append(by)
            return {}
        ws = mock.Mock()
        for pc_mic in (False, True):
            with mock.patch.object(self.app["assistant"], "ask", ask), mock.patch.object(server, "run_marker", run_marker), \
                    mock.patch.object(server, "statsy_problem", lambda *a: None), \
                    mock.patch.object(server.access, "sender", lambda *a: "screen"), \
                    mock.patch.object(server.access, "allows", lambda *a: True), \
                    mock.patch.object(modules, "owned", lambda app, mid, aw: aw), \
                    mock.patch.object(server, "broadcast", mock.AsyncMock()), \
                    mock.patch.object(server, "publish_usage", mock.AsyncMock()):
                await server.handle_ask(self.app, ws, "hi", spoken=True, pc_mic=pc_mic)
        self.assertEqual(got, ["screen", "pc"])

    async def test_a_crashed_task_of_a_module_that_is_on_is_restarted(self):
        calls = []

        async def todo_task(app):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            await asyncio.sleep(3600)
        quiet = {n: (lambda app: asyncio.sleep(3600)) for n in server.TASKS if n != "todo"}
        with mock.patch.object(modules.BY_ID["todos"], "needs", None), \
                mock.patch.dict(server.TASKS, dict(quiet, todo=todo_task)), mock.patch("builtins.print") as out:
            server.sync_modules(self.app)
            await asyncio.sleep(0.1)
            self.assertTrue(self.app["jobs"]["todo"].done())
            server.sync_modules(self.app)
            await asyncio.sleep(0.1)
            self.assertEqual(len(calls), 2)
            self.assertFalse(self.app["jobs"]["todo"].done())
            self.assertTrue(any("crashed" in str(c) for c in out.call_args_list))
            self.app["jobs"]["todo"].cancel()

    async def test_the_microphone_list_isnt_refreshed_while_the_pc_is_speaking(self):
        ws = mock.Mock(send_json=mock.AsyncMock())
        listed = mock.Mock(return_value={"type": "mics", "items": []})

        async def owned(app, mid, aw):
            return await aw
        with mock.patch.object(server, "mic_list", listed), mock.patch.object(modules, "owned", owned), \
                mock.patch.object(server.access, "module_off", lambda *a: False), \
                mock.patch.object(server.access, "allows", lambda *a: True), \
                mock.patch.object(modules, "message_on", lambda *a: True):
            await server.handle(self.app, ws, {"type": "mics"})
            self.app["tts"]._playing = object()
            await server.handle(self.app, ws, {"type": "mics"})
        self.assertEqual([c.args for c in listed.call_args_list], [(True,), (False,)])

    async def test_a_second_spoken_reply_doesnt_take_the_first_ones_end_signal(self):
        data = (b"RIFF", 0.1, "fake", 1)
        said = []

        async def broadcast(app, text):
            said.append(json.loads(text))

        async def owned(app, mid, aw):
            return await aw
        with mock.patch.object(self.app["tts"], "synth", lambda text: data), mock.patch.object(modules, "owned", owned), \
                mock.patch.object(server, "broadcast", broadcast), mock.patch("builtins.print"):
            r1 = await server.speak_reply(self.app, "Hello there", force=True)
            first = said[-1]["id"]
            r2 = await server.speak_reply(self.app, "A test line", force=True)
            await server.handle_conv(self.app, None, {"op": "spoken", "id": first})
        self.assertTrue(r1["ev"].is_set(), "its own clip ended")
        self.assertFalse(r2["ev"].is_set(), "the later clip is still playing")
        await asyncio.wait_for(server.wait_spoken(self.app, r1), 1)


class Updates(unittest.TestCase):
    def test_the_install_wait_covers_the_trays_two_hour_download(self):
        self.assertGreater(updates.INSTALL_WAIT, 2 * 3600)
