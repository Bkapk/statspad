# SPDX-License-Identifier: AGPL-3.0-or-later
"""W6: Statsy's providers. Each one answers through a mocked server (Ollama, OpenAI, Anthropic) or a fake CLI;
nothing here reaches the network or spends money. The prompt, the action allowlist and the marker rules are the
same for every provider.
Run: .venv\\Scripts\\python -m unittest -v tests.test_providers"""
import asyncio
import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestServer

from statspad import assistant, onboard, providers, server

KEY = "sk-test-" + "x" * 40
ACTIONS = {"play_pause": {"label": "Play / Pause"}, "lock": {"label": "Lock PC"}}
REPLY = "Pausing the music.\n[[run:play_pause]]\n[[todo:Call the bank]]\n[[run:lock]]"


class Mock:
    """One fake provider endpoint: records each request, answers with REPLY in the provider's stream format."""

    # how the stream ends after REPLY's pieces (markers included)
    ENDS = {
        "error": {"ollama": b'{"error": "upstream failed for key %s"}\n' % KEY.encode(),
                  "openai": b'data: {"error": {"message": "upstream failed for key %s"}}\n\n' % KEY.encode(),
                  "anthropic": b'event: error\ndata: {"type": "error", "error": {"message": "failed %s"}}\n\n'
                               % KEY.encode()},
        "malformed": {"ollama": b'{"message": {"content": "half\n', "openai": b"data: {not json\n\n",
                      "anthropic": b"data: [1, 2]\n\n"},
        "truncated": {"ollama": b"", "openai": b"", "anthropic": b""},
    }

    NATURAL = {"ollama": "stop", "openai": "stop", "anthropic": "end_turn"}

    def __init__(self, kind, status=200, hold=None, end="complete", stop="natural"):
        self.kind, self.status, self.hold, self.end, self.seen = kind, status, hold, end, []
        self.stop = self.NATURAL[kind] if stop == "natural" else stop      # None: no reason given at all

    async def handle(self, req):
        body = await req.json()
        self.seen.append({"path": req.path, "headers": dict(req.headers), "body": body})
        if self.status != 200:
            return web.json_response({"error": {"message": "Incorrect API key provided: %s" % KEY}},
                                     status=self.status)
        resp = web.StreamResponse(headers={"Content-Type": "application/x-ndjson" if self.kind == "ollama"
                                           else "text/event-stream"})
        await resp.prepare(req)
        pieces = [REPLY[:9], REPLY[9:30], REPLY[30:]]
        for i, p in enumerate(pieces):
            if self.hold is not None and i == 1:
                self.hold.set()
                await asyncio.sleep(30)                     # the test stops the reply here
            if self.kind == "ollama":
                line = {"message": {"role": "assistant", "content": p}, "done": False}
                await resp.write((json.dumps(line) + "\n").encode())
            elif self.kind == "openai":
                await resp.write(("data: %s\n\n" % json.dumps({"choices": [{"delta": {"content": p}}]})).encode())
            else:
                await resp.write(("event: content_block_delta\ndata: %s\n\n" % json.dumps(
                    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": p}})).encode())
        if self.end != "complete":
            await resp.write(self.ENDS[self.end][self.kind])
            return resp                                     # the stream closes without its completion event
        # the stream's own end, with the provider's reason for ending the answer
        if self.kind == "ollama":
            end = {"done": True}
            if self.stop is not None:
                end["done_reason"] = self.stop
            await resp.write((json.dumps(end) + "\n").encode())
        elif self.kind == "openai":
            if self.stop is not None:
                await resp.write(("data: %s\n\n" % json.dumps(
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": self.stop}]})).encode())
            await resp.write(b"data: [DONE]\n\n")
        else:
            if self.stop is not None:
                await resp.write(("event: message_delta\ndata: %s\n\n" % json.dumps(
                    {"type": "message_delta", "delta": {"stop_reason": self.stop, "stop_sequence": None},
                     "usage": {"output_tokens": 9}})).encode())
            await resp.write(b'event: message_stop\ndata: {"type": "message_stop"}\n\n')
        return resp


class Script:
    """A fake endpoint that writes a scripted stream: ("text", t), ("stop", reason), ("meta",), ("end",)."""

    def __init__(self, kind, steps):
        self.kind, self.steps = kind, steps

    def event(self, step):
        k = step[0]
        if self.kind == "openai":
            ev = {"text": lambda: {"choices": [{"index": 0, "delta": {"content": step[1]}}]},
                  "stop": lambda: {"choices": [{"index": 0, "delta": {}, "finish_reason": step[1]}]},
                  "meta": lambda: {"choices": [], "usage": {"completion_tokens": 9}}}.get(k)
            return b"data: [DONE]\n\n" if k == "end" else ("data: %s\n\n" % json.dumps(ev())).encode()
        ev = {"text": lambda: {"type": "content_block_delta", "index": 0,
                               "delta": {"type": "text_delta", "text": step[1]}},
              "stop": lambda: {"type": "message_delta", "delta": {"stop_reason": step[1], "stop_sequence": None},
                               "usage": {"output_tokens": 9}},
              "meta": lambda: {"type": "ping"},
              "end": lambda: {"type": "message_stop"}}[k]()
        return ("event: %s\ndata: %s\n\n" % (ev["type"], json.dumps(ev))).encode()

    async def handle(self, req):
        await req.json()
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(req)
        for s in self.steps:
            await resp.write(self.event(s))
        return resp


PATHS = {"ollama": "/api/chat", "openai": "/v1/chat/completions", "anthropic": "/v1/messages"}


class Providers(unittest.IsolatedAsyncioTestCase):
    async def serve(self, mock_):
        app = web.Application()
        app.router.add_post(PATHS[mock_.kind], mock_.handle)
        srv = TestServer(app, host="127.0.0.1")
        await srv.start_server()
        self.addAsyncCleanup(srv.close)
        p = mock.patch.object(providers.HTTP[mock_.kind], "url", str(srv.make_url("")).rstrip("/"))
        p.start()
        self.addCleanup(p.stop)

    def make(self):
        a = assistant.Assistant({"assistant": {"actions": ["play_pause"]}}, tempfile.mkdtemp())
        self.addAsyncCleanup(a.close)
        return a

    async def ask(self, a, engine, model="m-1", key=None):
        partial, ran = [], []

        async def on_text(t):
            partial.append(t)

        async def run_marker(kind, value):
            ran.append((kind, value))
            return {"kind": kind, "label": value, "ok": kind == "todo" or value in a.allowed}
        entry = await a.ask("Pause the music", ACTIONS, {"stats": {"cpu": 12}}, on_text, lambda ev: None, run_marker,
                            model=model, engine=engine, key=key)
        return entry, partial, ran

    async def test_each_http_provider_streams_the_same_prompt_and_markers(self):
        systems = {}
        for kind in ("ollama", "openai", "anthropic"):
            m = Mock(kind)
            await self.serve(m)
            a = self.make()
            entry, partial, ran = await self.ask(a, kind, key=None if kind == "ollama" else KEY)
            self.assertIsNone(entry["error"], kind)
            self.assertEqual(entry["text"], "Pausing the music.", kind)
            self.assertEqual((entry["engine"], entry["model"]), (kind, "m-1"))
            self.assertTrue(partial, kind)
            self.assertNotIn("[[", partial[-1])                 # markers never reach the screen
            # the server, not the model, runs markers: at most 3, through the same run_marker as the CLIs
            self.assertEqual(ran, [("run", "play_pause"), ("todo", "Call the bank"), ("run", "lock")])
            self.assertEqual([d["ok"] for d in entry["done"]], [True, True, False])    # lock isn't allowed
            body = m.seen[0]["body"]
            self.assertEqual(body["model"], "m-1")
            self.assertTrue(body["stream"])
            system = body["system"] if kind == "anthropic" else body["messages"][0]["content"]
            user = body["messages"][-1]["content"]
            self.assertIn("[[run:ID]]", system)
            self.assertIn("play_pause = Play / Pause", system)
            self.assertNotIn("lock = Lock PC", system)          # only the assistant allowlist
            self.assertIn("User: Pause the music", user)
            systems[kind] = system
        self.assertEqual(len(set(systems.values())), 1, "one system text for every provider")

    async def test_only_a_complete_answer_runs_markers(self):
        # each provider sent REPLY (with complete markers) and then closed without its completion event,
        # reported an error mid-stream, or sent a malformed chunk: the answer was accepted and the markers ran
        for end in ("truncated", "error", "malformed"):
            for kind in ("ollama", "openai", "anthropic"):
                with self.subTest(end=end, kind=kind):
                    await self.serve(Mock(kind, end=end))
                    entry, partial, ran = await self.ask(self.make(), kind, key=None if kind == "ollama" else KEY)
                    self.assertEqual(ran, [], "no marker runs from an incomplete answer")
                    self.assertEqual(entry["done"], [])
                    self.assertEqual(entry["text"], "")
                    self.assertTrue(entry["error"])
                    self.assertIn("nothing was done", entry["error"])
                    self.assertNotIn(KEY[:12], entry["error"])          # no upstream text echoed
                    self.assertNotIn("upstream", entry["error"])

    # every stop reason each provider can give. Only a natural stop runs markers; any other
    # reason (or none) shows the text with "cut off" and runs nothing.
    STOPS = {
        "ollama": {"stop": True, "length": False, "load": False, "unload": False, None: False},
        "openai": {"stop": True, "length": False, "content_filter": False, "tool_calls": False,
                   "function_call": False, None: False},
        "anthropic": {"end_turn": True, "stop_sequence": True, "max_tokens": False, "refusal": False,
                      "tool_use": False, "pause_turn": False, "model_context_window_exceeded": False, None: False},
    }

    async def test_only_a_natural_stop_runs_markers(self):
        for kind, reasons in self.STOPS.items():
            for reason, natural in reasons.items():
                with self.subTest(kind=kind, reason=reason):
                    await self.serve(Mock(kind, stop=reason))
                    entry, _p, ran = await self.ask(self.make(), kind, key=None if kind == "ollama" else KEY)
                    if natural:
                        self.assertIsNone(entry["error"])
                        self.assertEqual(ran, [("run", "play_pause"), ("todo", "Call the bank"), ("run", "lock")])
                    else:
                        self.assertEqual(ran, [], "a reply that didn't end naturally ran a marker")
                        self.assertEqual(entry["done"], [])
                        self.assertIn("cut off", entry["error"])
                        self.assertIn("nothing was done", entry["error"])
                        self.assertEqual(entry["text"], "Pausing the music.")     # shown, markers stripped

    # the stream is a one-way state machine. After the first stop reason, any text or a second
    # stop reason (even the same one) makes the whole reply unclean: an error, nothing shown, no marker. Metadata
    # after the stop (OpenAI's usage chunk, Anthropic's ping) is allowed.
    MARK = "\n[[todo:QA marker]]"
    LIMIT = {"openai": "length", "anthropic": "max_tokens"}
    ORDER = [
        ("marker after the natural stop", lambda n, l: [("text", "OK."), ("stop", n), ("text", Providers.MARK),
                                                        ("end",)], False),
        ("natural stop after a token limit", lambda n, l: [("text", "OK." + Providers.MARK), ("stop", l),
                                                           ("stop", n), ("end",)], False),
        ("the same natural stop twice", lambda n, l: [("text", "OK." + Providers.MARK), ("stop", n), ("stop", n),
                                                      ("end",)], False),
        ("a token limit after the natural stop", lambda n, l: [("text", "OK." + Providers.MARK), ("stop", n),
                                                               ("stop", l), ("end",)], False),
        ("metadata after the natural stop", lambda n, l: [("text", "OK." + Providers.MARK), ("stop", n), ("meta",),
                                                          ("end",)], True),
    ]

    async def test_nothing_may_follow_the_stop(self):
        for kind in ("openai", "anthropic"):
            for name, steps, clean in self.ORDER:
                with self.subTest(kind=kind, case=name):
                    app = web.Application()
                    app.router.add_post(PATHS[kind], Script(kind, steps(Mock.NATURAL[kind], self.LIMIT[kind])).handle)
                    srv = TestServer(app, host="127.0.0.1")
                    await srv.start_server()
                    self.addAsyncCleanup(srv.close)
                    with mock.patch.object(providers.HTTP[kind], "url", str(srv.make_url("")).rstrip("/")):
                        entry, _p, ran = await self.ask(self.make(), kind, key=KEY)
                    if clean:
                        self.assertIsNone(entry["error"])
                        self.assertEqual(ran, [("todo", "QA marker")])
                        self.assertEqual(entry["text"], "OK.")
                    else:
                        self.assertEqual(ran, [], "content or a second reason after the stop ran a marker")
                        self.assertEqual(entry["done"], [])
                        self.assertIn("wasn't clean, so nothing was done", entry["error"])
                        self.assertEqual(entry["text"], "")

    async def test_upstream_error_text_never_reaches_the_screen(self):
        # statuses without a canned reason passed the provider's own message on
        for status in (400, 401, 418, 500, 503):
            for kind in ("ollama", "openai", "anthropic"):
                with self.subTest(status=status, kind=kind):
                    await self.serve(Mock(kind, status=status))
                    entry, _p, ran = await self.ask(self.make(), kind, key=None if kind == "ollama" else KEY)
                    self.assertIn("(HTTP %d)" % status, entry["error"])
                    self.assertNotIn("Incorrect API key", entry["error"])
                    self.assertNotIn(KEY[:12], entry["error"])
                    self.assertEqual(ran, [])

    async def test_a_redirect_is_never_followed(self):
        # a 307 to another host delivered Anthropic's x-api-key there
        for kind in ("ollama", "openai", "anthropic"):
            with self.subTest(kind=kind):
                other = Mock(kind)                           # the redirect's target: must never be asked
                app2 = web.Application()
                app2.router.add_post(PATHS[kind], other.handle)
                srv2 = TestServer(app2, host="127.0.0.1")
                await srv2.start_server()
                self.addAsyncCleanup(srv2.close)
                target = str(srv2.make_url(PATHS[kind]))

                async def redirect(req):
                    raise web.HTTPTemporaryRedirect(target)
                app1 = web.Application()
                app1.router.add_post(PATHS[kind], redirect)
                srv1 = TestServer(app1, host="127.0.0.1")
                await srv1.start_server()
                self.addAsyncCleanup(srv1.close)
                p = mock.patch.object(providers.HTTP[kind], "url", str(srv1.make_url("")).rstrip("/"))
                p.start()
                self.addCleanup(p.stop)
                entry, _p, ran = await self.ask(self.make(), kind, key=None if kind == "ollama" else KEY)
                self.assertEqual(other.seen, [], "the redirect was followed")
                self.assertIn("(HTTP 307)", entry["error"])
                self.assertEqual(ran, [])

    async def test_the_key_goes_only_in_the_auth_header(self):
        for kind, header, value in (("openai", "Authorization", "Bearer " + KEY), ("anthropic", "x-api-key", KEY)):
            m = Mock(kind)
            await self.serve(m)
            entry, _p, _r = await self.ask(self.make(), kind, key=KEY)
            self.assertEqual(m.seen[0]["headers"].get(header), value)
            self.assertNotIn(KEY, json.dumps(m.seen[0]["body"]))
            self.assertNotIn(KEY, json.dumps(entry))
        self.assertEqual(m.seen[0]["headers"].get("anthropic-version"), "2023-06-01")

    async def test_a_refused_key_is_a_short_error_without_the_key(self):
        for kind in ("openai", "anthropic"):
            await self.serve(Mock(kind, status=401))
            entry, _p, ran = await self.ask(self.make(), kind, key=KEY)
            self.assertIn("API key was refused", entry["error"])
            self.assertNotIn(KEY[:12], entry["error"])
            self.assertEqual(ran, [])

    async def test_ollama_not_running(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()                                          # nothing listens there now
        with mock.patch.object(providers.HTTP["ollama"], "url", "http://127.0.0.1:%d" % port):
            entry, _p, _r = await self.ask(self.make(), "ollama", model="llama3.2:3b")
        self.assertIn("Ollama isn't running", entry["error"])

    async def test_stop_ends_an_http_reply(self):
        held = asyncio.Event()
        await self.serve(Mock("ollama", hold=held))
        a = self.make()
        job = asyncio.ensure_future(self.ask(a, "ollama"))
        await asyncio.wait_for(held.wait(), 5)
        a.cancel()
        entry, _p, ran = await asyncio.wait_for(job, 5)
        self.assertEqual(entry["error"], "stopped")
        self.assertEqual(ran, [])

    def test_no_key_or_no_model_makes_the_provider_unavailable_with_a_reason(self):
        a = assistant.Assistant({}, tempfile.mkdtemp())
        self.assertEqual(a.status("openai", "gpt-x", None), "No OpenAI key yet: add it in setup")
        self.assertEqual(a.status("anthropic", "claude-x", ""), "No Anthropic key yet: add it in setup")
        self.assertEqual(a.status("ollama", "", None), "Pick an Ollama model in setup")
        self.assertIsNone(a.status("ollama", "llama3.2:3b", None))
        self.assertIsNone(a.status("openai", "gpt-x", KEY))
        off = assistant.Assistant({"assistant": {"enabled": False}}, tempfile.mkdtemp())
        self.assertEqual(off.status("ollama", "llama3.2:3b"), "Assistant is off in config.json")

    def test_default_models_and_config_override(self):
        a = assistant.Assistant({"assistant": {"models": {"openai": "gpt-own", "bogus": "x"}}}, tempfile.mkdtemp())
        self.assertEqual(a.default_models, {"openai": "gpt-own", "anthropic": providers.DEFAULT_MODELS["anthropic"]})


FAKE_CLAUDE = r'''
import json, sys
sys.stdin.read()
for piece in ("Pausing ", "the music.\n[[run:play_pause]]"):
    print(json.dumps({"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": piece}}}), flush=True)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "result": "Pausing the music.\n[[run:play_pause]]"}), flush=True)
'''


FAKE_CLAUDE_FAILS = r'''
import json, sys, time
sys.stdin.read()
how = sys.argv[1]
text = "Pausing the music.\n[[run:play_pause]]\n[[todo:Call the bank]]"
print(json.dumps({"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": text}}}), flush=True)
if how == "exit":
    sys.exit(3)
if how == "hang":
    time.sleep(60)
if how == "is_error":
    print(json.dumps({"type": "result", "is_error": True, "result": text}), flush=True)
# exit 0 with only partial output, or a final object that isn't a clean success
if how == "partial":
    sys.exit(0)
if how == "max_turns":
    print(json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": False, "result": text}), flush=True)
if how == "no_is_error":
    print(json.dumps({"type": "result", "subtype": "success", "result": text}), flush=True)
if how == "not_text":
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": [text]}), flush=True)
'''


class InstalledCli(unittest.IsolatedAsyncioTestCase):
    async def test_a_failed_or_killed_cli_runs_no_markers(self):
        # the same rule for the CLI path; the text has complete markers each time
        d = tempfile.mkdtemp()
        script = os.path.join(d, "fake_claude_fails.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(FAKE_CLAUDE_FAILS)
        for how in ("exit", "hang", "is_error", "partial", "max_turns", "no_is_error", "not_text"):
            with self.subTest(how=how):
                a = assistant.Assistant({"assistant": {"actions": ["play_pause"], "timeout": 2}}, d)
                a.exe = sys.executable
                ran = []

                async def run_marker(kind, value):
                    ran.append((kind, value))
                    return {"kind": kind, "ok": True}

                async def on_text(t):
                    pass
                with mock.patch.object(assistant, "base_cmd", lambda *a_, **k: [sys.executable, script, how]):
                    entry = await a.ask("Pause the music", ACTIONS, {}, on_text, lambda ev: None, run_marker,
                                        engine="claude")
                self.assertEqual(ran, [], how)
                self.assertEqual(entry["done"], [])
                self.assertTrue(entry["error"], how)


    async def test_the_cli_path_uses_the_same_prompt_and_markers(self):
        d = tempfile.mkdtemp()
        script = os.path.join(d, "fake_claude.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(FAKE_CLAUDE)
        seen = {}

        def cmd(exe, model, system_file, effort=None):
            seen["system"] = open(system_file, encoding="utf-8").read()
            return [sys.executable, script]
        a = assistant.Assistant({"assistant": {"actions": ["play_pause"]}}, d)
        a.exe = sys.executable
        ran = []

        async def run_marker(kind, value):
            ran.append((kind, value))
            return {"kind": kind, "ok": True}

        async def on_text(t):
            pass
        with mock.patch.object(assistant, "base_cmd", cmd):
            entry = await a.ask("Pause the music", ACTIONS, {}, on_text, lambda ev: None, run_marker,
                                engine="claude")
        self.assertIsNone(entry["error"])
        self.assertEqual(entry["text"], "Pausing the music.")
        self.assertEqual(ran, [("run", "play_pause")])
        self.assertEqual(seen["system"], a.system_for(ACTIONS, {}))


class ClaudeShim(unittest.TestCase):
    """A claude.cmd shim runs through cmd.exe, which re-parses the arguments; the system text was one
    of them, so a crafted line in it ran a command."""

    def test_shims_are_never_run(self):
        d = tempfile.mkdtemp()
        for name in ("claude.cmd", "claude.bat", "claude.ps1"):
            with self.subTest(name=name):
                shim = os.path.join(d, name)
                open(shim, "w").close()
                exe, problem = assistant.find_claude(shim)
                self.assertIsNone(exe)
                self.assertIn("doesn't run", problem)
                a = assistant.Assistant({"assistant": {"claude_path": shim}}, d)
                self.assertIn("doesn't run", a.status("claude"))
        exe, problem = assistant.find_claude(sys.executable)          # a real executable is used as it is
        self.assertEqual((exe, problem), (sys.executable, None))

    def test_an_npm_shim_resolves_to_node_and_its_cli(self):
        d = tempfile.mkdtemp()
        shim = os.path.join(d, "claude.cmd")
        open(shim, "w").close()
        cli = os.path.join(d, "node_modules", "@anthropic-ai", "claude-code", "cli.js")
        os.makedirs(os.path.dirname(cli))
        open(cli, "w").close()
        with mock.patch.object(assistant.shutil, "which", lambda n: sys.executable if n.startswith("node") else None):
            exe, problem = assistant.find_claude(shim)
        self.assertEqual((exe, problem), ([sys.executable, cli], None))
        self.assertEqual(assistant.base_cmd(exe, "sonnet", "f.md")[:2], [sys.executable, cli])

    def test_the_system_text_never_goes_in_argv(self):
        evil = 'x" & echo PWNED>marker.txt & rem "'
        a = assistant.Assistant({"name": evil, "assistant": {"actions": []}}, tempfile.mkdtemp())
        system = a.system_for({}, {"todos": [evil]})
        f = a.system_file(system)
        cmd = assistant.base_cmd("claude.exe", "sonnet", f)
        self.assertNotIn("--system-prompt", cmd)
        self.assertEqual(cmd[cmd.index("--system-prompt-file") + 1], str(f))
        self.assertFalse(any("PWNED" in part for part in cmd))
        self.assertEqual(open(f, encoding="utf-8").read(), system)


class OllamaIsLoopbackOnly(unittest.TestCase):
    """Ollama has no TLS, so its prompts are plain HTTP. That is only acceptable on loopback, and the
    manual says so (docs/manual.md, the user guide's Assistant section, which was the README's until W7)."""

    def test_every_ollama_address_is_loopback_and_the_docs_say_plain_http(self):
        import ipaddress
        from urllib.parse import urlsplit
        for url in (providers.OLLAMA_URL, providers.HTTP["ollama"].url, onboard.OLLAMA):
            self.assertTrue(ipaddress.ip_address(urlsplit(url).hostname).is_loopback, url)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "docs", "manual.md"), encoding="utf-8") as f:
            readme = " ".join(f.read().split())
        self.assertIn("Ollama speaks plain HTTP, so the prompt goes unencrypted over loopback", readme)


class Route(unittest.IsolatedAsyncioTestCase):
    """server.statsy_route: setup's provider decides; "cli" and "none" keep the Settings engine."""

    def app(self, provider, model=""):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "setup.json"), "w") as f:
            json.dump({"done": True, "provider": provider, "model": model}, f)
        return server.make_app({"lhm_url": "", "actions": [], "media": False, "assistant": {"actions": []}}, d)

    async def test_route_status_and_hello(self):
        app = self.app("ollama", "llama3.2:3b")
        r = server.statsy_route(app)
        self.assertEqual((r["engine"], r["model"]), ("ollama", "llama3.2:3b"))
        h = server.hello(app)["assistant"]
        self.assertEqual((h["provider"], h["label"], h["status"]), ("ollama", "Ollama · llama3.2:3b", None))
        app = self.app("anthropic")
        r = server.statsy_route(app)
        self.assertEqual(r["model"], providers.DEFAULT_MODELS["anthropic"])
        self.assertEqual(server.statsy_problem(app), "No Anthropic key yet: add it in setup")
        self.assertEqual(server.hello(app)["assistant"]["status"], "No Anthropic key yet: add it in setup")
        app = self.app("none")
        self.assertEqual(server.statsy_route(app)["engine"], "claude")
        self.assertEqual(server.hello(app)["assistant"]["label"], "")

    async def test_a_question_without_a_key_gets_the_reason_and_sends_nothing(self):
        app = self.app("openai")
        sent = []

        class WS:
            closed = False

            async def send_str(self, s):
                sent.append(json.loads(s))
        with mock.patch.object(providers.OpenAI, "reply", side_effect=AssertionError("no request without a key")):
            entry = await server.handle_ask(app, WS(), "hi")
        self.assertEqual(entry["error"], "No OpenAI key yet: add it in setup")
        self.assertEqual(sent[0]["type"], "chat_done")

    async def test_an_unexpected_failure_shows_no_upstream_text(self):
        # server.handle_ask put str(e) on every screen and printed it in full
        app = self.app("ollama", "llama3.2:3b")
        boom = RuntimeError("upstream said: Incorrect API key provided: %s" % KEY)
        out = io.StringIO()
        with mock.patch.object(app["assistant"], "ask", side_effect=boom), contextlib.redirect_stdout(out):
            entry = await server.handle_ask(app, None, "hi")
        self.assertEqual(entry["error"], "Assistant failed (RuntimeError)")
        self.assertNotIn(KEY[:12], out.getvalue())
        self.assertNotIn("upstream said", out.getvalue())
        self.assertIn("RuntimeError", out.getvalue())

    def test_setup_no_longer_says_coming_soon(self):
        self.assertEqual(onboard.COMING_SOON, ())


class HistoryRetention(unittest.TestCase):
    def test_history_keeps_what_the_screen_shows(self):
        # the screen lists 60 messages and warns when there are more; a reconnect must not cut it to fewer
        self.assertGreaterEqual(assistant.MAX_HISTORY_KEEP, 60)
        a = assistant.Assistant({}, tempfile.mkdtemp())
        a.history = [{"role": "user", "text": str(i), "at": 0} for i in range(90)]
        del a.history[:-assistant.MAX_HISTORY_KEEP]
        self.assertEqual(len(a.history), assistant.MAX_HISTORY_KEEP)
        self.assertEqual(a.history[-1]["text"], "89")
