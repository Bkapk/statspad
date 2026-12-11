# SPDX-License-Identifier: AGPL-3.0-or-later
"""statspad.ports: a taken port never stops the server; the chosen port is saved and kept; 8765 is never touched."""
import errno
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from statspad import paths, ports, server


def listener(port, host="127.0.0.1"):
    """A throwaway program holding a port (default: loopback only, like many local tools)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, port))
        s.listen(16)
    except OSError:
        s.close()
        raise
    return s


class Wire:
    """Every HTTP request urllib makes, answered by route(url, headers) -> (code, extra headers, JSON body) below the
    redirect and proxy handlers, so the CLI's own handlers run but nothing reaches a socket. The keychain is a mock
    holding a made-up key."""
    KEY = "TEST-ADMIN-KEY-not-real"

    def __init__(self, route):
        self.route, self.sent = route, []

    def urls(self):
        return [u.split("?")[0] for u, _, _ in self.sent]       # /hello carries the CLI's admin-proof nonce

    def key_sent(self):
        return any(self.KEY in str(h) for _, h, _ in self.sent)

    @staticmethod
    def origin(url):
        from urllib.parse import urlsplit
        u = urlsplit(url)
        return "%s://%s" % (u.scheme, u.netloc)

    def __enter__(self):
        import http.client
        import io
        import urllib.response
        from statspad import pairing

        def http_open(handler, req):
            url, headers = req.full_url, dict(req.header_items())
            self.sent.append((url, headers, req.host))
            code, extra, body = self.route(url, headers)
            msg = http.client.HTTPMessage()
            for k, v in extra.items():
                msg[k] = v
            msg["Content-Type"] = "application/json"
            r = urllib.response.addinfourl(io.BytesIO(json.dumps(body).encode()), msg, url, code)
            r.msg = http.client.responses.get(code, "")
            return r
        self.secrets = mock.Mock()
        self.secrets.return_value.get.return_value = self.KEY
        self.patches = [mock.patch("urllib.request.HTTPHandler.http_open", http_open),
                        mock.patch("urllib.request.HTTPSHandler.https_open", http_open),
                        mock.patch("socket.create_connection", side_effect=AssertionError("socket made")),
                        mock.patch.object(pairing, "Secrets", self.secrets)]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()
        return False


def statspad_mine(url, headers):
    """This data folder's Statspad (device id "mine")."""
    if "/hello" not in url:
        return 200, {}, {"ok": True}
    return 200, {}, {"app": "statspad", "id": "mine", "admin_proof": admin_proof(url)}


def admin_proof(url):
    """What the real server answers /hello?a=<nonce> with: HMAC under the admin key for that nonce, host and port."""
    from urllib.parse import parse_qs, urlsplit
    from statspad import pairing
    u = urlsplit(url)
    n = parse_qs(u.query)["a"][0]
    return pairing.hmac_hex(pairing.proof_key(Wire.KEY), "admin|%s|%s|%s" % (n, u.hostname, u.port or 80))


def free_range(n):
    """n neighbouring ports that are free right now (the suite never assumes 8790-8799 are free)."""
    for _ in range(50):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        first = probe.getsockname()[1]
        probe.close()
        if first + n > 65535 or any(p in ports.RESERVED for p in range(first, first + n)):
            continue
        held = []
        try:
            for p in range(first, first + n):
                held.append(listener(p, "0.0.0.0"))
            return first
        except OSError:
            continue
        finally:
            for h in held:
                h.close()
    raise unittest.SkipTest("no %d neighbouring free ports" % n)


class FakeBind:
    """Records every port asked for; `taken` ports answer None."""

    def __init__(self, taken=(), os_port=50001):
        self.taken, self.asked, self.os_port = set(taken), [], os_port

    def __call__(self, host, port):
        self.asked.append(port)
        if port in self.taken:
            return None
        return mock.Mock(getsockname=lambda: ("0.0.0.0", port or self.os_port))


class Choose(unittest.TestCase):
    def setUp(self):
        self.slept = []

    def choose(self, saved, fb, override=None):
        return ports.choose("0.0.0.0", saved, override, sleep=self.slept.append, bind=fb)

    def test_first_run_uses_8790_when_free(self):
        fb = FakeBind()
        _s, port, note = self.choose(None, fb)
        self.assertEqual((port, note, fb.asked, self.slept), (8790, "", [8790], []))

    def test_first_run_8790_taken_takes_8791_without_waiting(self):
        fb = FakeBind(taken={8790})
        _s, port, note = self.choose(None, fb)
        self.assertEqual(port, 8791)
        self.assertEqual(self.slept, [], "the first run doesn't wait")
        self.assertIn("8790 is in use", note)

    def test_8790_and_8791_taken_takes_8792(self):
        fb = FakeBind(taken={8790, 8791})
        self.assertEqual(self.choose(None, fb)[1], 8792)

    def test_saved_port_is_kept(self):
        fb = FakeBind()
        _s, port, note = self.choose(8793, fb)
        self.assertEqual((port, note, fb.asked), (8793, "", [8793]))

    def test_saved_port_held_briefly_waits_with_backoff(self):
        class Later(FakeBind):
            def __call__(self, host, port):
                if len(self.asked) == 3:
                    self.taken.discard(8793)            # the other program lets go on the 3rd try
                return FakeBind.__call__(self, host, port)
        fb = Later(taken={8793})
        _s, port, note = self.choose(8793, fb)
        self.assertEqual((port, note), (8793, ""))
        self.assertEqual(self.slept, [0.25, 0.5, 1.0], "backoff, and no more than needed")

    def test_saved_port_still_held_moves_to_the_next_free_one(self):
        fb = FakeBind(taken={8790})
        _s, port, note = self.choose(8790, fb)
        self.assertEqual(port, 8791)
        self.assertEqual(self.slept, list(ports.WAIT), "waited a few seconds first")
        self.assertLess(sum(self.slept), 5)
        self.assertIn("moved to port 8791", note)

    def test_saved_port_outside_the_range_moves_into_the_range(self):
        fb = FakeBind(taken={51000})
        self.assertEqual(self.choose(51000, fb)[1], 8790)

    def test_whole_range_taken_gets_a_port_from_the_os(self):
        fb = FakeBind(taken=set(range(8790, 8800)), os_port=53111)
        _s, port, note = self.choose(8790, fb)
        self.assertEqual(port, 53111)
        self.assertEqual(fb.asked[-1], 0)
        self.assertIn("53111", note)

    def test_nothing_free_at_all_fails_clearly(self):
        fb = FakeBind(taken=set(range(8790, 8800)) | {0})
        with self.assertRaises(ports.PortTaken):
            self.choose(None, fb)

    def test_8765_is_never_asked_for(self):
        for saved in (None, 8765, 8790):
            fb = FakeBind(taken=set(range(8790, 8800)))
            self.choose(saved, fb)
            self.assertNotIn(8765, fb.asked)
        self.assertNotIn(8765, ports.candidates(8765, 8760, 8770))

    def test_a_saved_8765_is_not_used(self):
        fb = FakeBind()
        _s, port, note = self.choose(8765, fb)
        self.assertEqual(port, 8790)
        self.assertIn("reserved", note)

    def test_override_is_strict(self):
        fb = FakeBind()
        self.assertEqual(self.choose(8790, fb, override=9000)[1], 9000)
        fb = FakeBind(taken={9000})
        with self.assertRaises(ports.PortTaken) as e:
            self.choose(8790, fb, override=9000)
        self.assertIn("STATSPAD_PORT", str(e.exception))
        self.assertEqual(fb.asked, [9000], "no fallback and no waiting for an override")
        with self.assertRaises(ports.PortTaken):
            self.choose(None, FakeBind(), override=8765)


class RealSockets(unittest.TestCase):
    """The real bind(): a port another program holds is never shared."""

    def test_bind_refuses_a_port_held_on_loopback_only(self):
        p = free_range(1)
        held = listener(p)                                     # 127.0.0.1 only
        try:
            self.assertIsNone(ports.bind("0.0.0.0", p))
        finally:
            held.close()

    def test_bind_refuses_a_port_held_everywhere(self):
        p = free_range(1)
        held = listener(p, "0.0.0.0")
        try:
            self.assertIsNone(ports.bind("0.0.0.0", p))
        finally:
            held.close()

    def test_bind_takes_a_free_port_and_holds_it(self):
        p = free_range(1)
        s = ports.bind("0.0.0.0", p)
        try:
            self.assertIsNotNone(s)
            self.assertEqual(s.getsockname()[1], p)
            with self.assertRaises(OSError):
                listener(p)                                    # nobody else gets it, not even on loopback
        finally:
            s.close()

    def test_a_listener_that_times_out_counts_as_taken_on_posix(self):
        for result in (errno.EWOULDBLOCK, errno.ETIMEDOUT):
            with mock.patch("socket.socket") as sock:
                sock.return_value.connect_ex.return_value = result
                self.assertEqual(ports.answers_here(45678), os.name != "nt")
        with mock.patch("socket.socket") as sock:
            sock.return_value.connect_ex.return_value = errno.ECONNREFUSED
            self.assertFalse(ports.answers_here(45678))

    def test_bind_never_touches_8765(self):
        with mock.patch("socket.socket", side_effect=AssertionError("8765 touched")):
            self.assertIsNone(ports.bind("0.0.0.0", 8765))
            self.assertTrue(ports.answers_here(8765))

    def test_one_then_two_taken_ports_are_skipped(self):
        first = free_range(4)
        held = [listener(first)]
        try:
            s, port, _ = ports.choose("0.0.0.0", None, first=first, last=first + 3, sleep=lambda d: None)
            s.close()
            self.assertEqual(port, first + 1)
        finally:
            for h in held:
                h.close()
        # a fresh range: on macOS a port the app just closed sits in TIME_WAIT and can't be held again at once
        first = free_range(4)
        held = [listener(first), listener(first + 1)]
        try:
            s, port, note = ports.choose("0.0.0.0", first, first=first, last=first + 3, sleep=lambda d: None)
            s.close()
            self.assertEqual(port, first + 2)
            self.assertIn("moved to port %d" % (first + 2), note)
        finally:
            for h in held:
                h.close()

    def test_whole_range_taken_falls_back_to_an_os_port(self):
        first = free_range(2)
        held = [listener(first), listener(first + 1)]
        try:
            s, port, _ = ports.choose("0.0.0.0", None, first=first, last=first + 1, sleep=lambda d: None)
            s.close()
            self.assertNotIn(port, (first, first + 1, 8765))
            self.assertGreater(port, 0)
        finally:
            for h in held:
                h.close()


class Save(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="statspad-ports-"))
        self.cfg = self.dir / "config.json"
        self.cfg.write_text(json.dumps({"port": 8790, "actions": [{"id": "mute"}], "mdns": False}), encoding="utf-8")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, True)

    def test_save_keeps_everything_else(self):
        self.assertTrue(ports.save(self.cfg, 8791))
        self.assertEqual(json.loads(self.cfg.read_text(encoding="utf-8")),
                         {"port": 8791, "actions": [{"id": "mute"}], "mdns": False})
        self.assertFalse((self.dir / "config.tmp").exists())

    def test_save_remembers_the_ports_it_moved_away_from(self):
        self.assertTrue(ports.save(self.cfg, 8791, before=8790))
        self.assertTrue(ports.save(self.cfg, 8792, before=8791))
        cfg = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertEqual((cfg["port"], cfg["old_ports"]), (8792, [8791, 8790]))
        for p in (8793, 8794, 8795, 8790):
            ports.save(self.cfg, p, before=json.loads(self.cfg.read_text(encoding="utf-8"))["port"])
        cfg = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertEqual((cfg["port"], cfg["old_ports"]), (8790, [8795, 8794, 8793, 8792]), "newest first, 4 at most")
        self.assertEqual(ports.ladder_ports(cfg, 8790), set(range(8790, 8800)))
        self.assertEqual(ports.ladder_ports({"old_ports": [51234, "x", True]}, 50000),
                         set(range(8790, 8800)) | {50000, 51234})
        self.assertNotIn(8765, ports.ladder_ports({"old_ports": []}, 8790))
        self.assertNotIn(8765, ports.ladder_ports({"old_ports": [8765]}, 8790))   # an old manual 8765 stays out

    def test_save_failure_is_reported_not_raised(self):
        self.cfg.write_text("not json", encoding="utf-8")
        self.assertFalse(ports.save(self.cfg, 8791))
        self.assertFalse(ports.save(self.dir / "missing.json", 8791))

    def test_saved_port_reads_only_real_ports(self):
        self.assertEqual(ports.saved_port({"port": 8792}), 8792)
        self.assertEqual(ports.saved_port({"port": "8792"}), 8792)
        for bad in ({}, {"port": None}, {"port": True}, {"port": 0}, {"port": 70000}, {"port": "x"}, None):
            self.assertIsNone(ports.saved_port(bad))

    def run_listen(self, cfg, first_run, env=None, result=(None, 8791, "port 8790 is in use")):
        sock = mock.Mock()
        env = dict(env or {}, STATSPAD_CONFIG=str(self.cfg))
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(ports, "choose", return_value=(sock, result[1], result[2])) as ch, \
                mock.patch("builtins.print") as pr:
            got = server.listen(cfg, first_run)
        return got, ch, " ".join(str(c.args[0]) for c in pr.call_args_list)

    def test_listen_saves_a_moved_port(self):
        cfg = json.loads(self.cfg.read_text(encoding="utf-8"))
        (_sock, port), ch, out = self.run_listen(cfg, first_run=False)
        self.assertEqual(port, 8791)
        self.assertEqual(ch.call_args.args[1:], (8790, None), "the saved port, no override")
        saved = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertEqual((saved["port"], saved["old_ports"]), (8791, [8790]))
        self.assertEqual((cfg["port"], cfg["old_ports"]), (8791, [8790]), "the running server knows it too")
        self.assertIn("Paired screens find it there", out)

    def test_listen_on_first_run_does_not_wait_for_the_example_port(self):
        cfg = json.loads(self.cfg.read_text(encoding="utf-8"))
        _got, ch, _out = self.run_listen(cfg, first_run=True)
        self.assertIsNone(ch.call_args.args[1])

    def test_listen_with_an_override_saves_nothing(self):
        cfg = json.loads(self.cfg.read_text(encoding="utf-8"))
        (_sock, port), ch, _out = self.run_listen(cfg, False, {"STATSPAD_PORT": "9123"}, (None, 9123, ""))
        self.assertEqual(ch.call_args.args[2], 9123)
        self.assertEqual(json.loads(self.cfg.read_text(encoding="utf-8"))["port"], 8790, "the stored port stays")

    def test_listen_stops_clearly_when_the_override_is_taken(self):
        with mock.patch.dict(os.environ, {"STATSPAD_PORT": "9123", "STATSPAD_CONFIG": str(self.cfg)}), \
                mock.patch.object(ports, "choose", side_effect=ports.PortTaken("port 9123 is in use")):
            with self.assertRaises(SystemExit) as e:
                server.listen({}, False)
        self.assertIn("9123", str(e.exception))
        with mock.patch.dict(os.environ, {"STATSPAD_PORT": "abc"}):
            self.assertRaises(SystemExit, server.listen, {}, False)

    def test_cli_port_follows_the_saved_port(self):
        from statspad import cli
        ports.save(self.cfg, 8794)
        with mock.patch.dict(os.environ, {"STATSPAD_CONFIG": str(self.cfg)}):
            self.assertEqual(cli.port(), 8794)
            with mock.patch.dict(os.environ, {"STATSPAD_PORT": "9001"}):
                self.assertEqual(cli.port(), 9001)
        self.assertEqual(paths.DEFAULT_PORT, ports.FIRST)


class Check(unittest.TestCase):
    """PORT-5/PORT-6: one rule for every port Statspad reads, applied before any socket or URL."""

    def test_good_ports_pass(self):
        for v, want in ((8790, 8790), ("8791", 8791), (" 8792 ", 8792), (1, 1), (65535, 65535)):
            self.assertEqual(ports.check(v), want)

    def test_zero_reserved_and_out_of_range_are_refused(self):
        for bad in (0, "0", 8765, "8765", 65536, 70000, -1, "-1", "abc", "", None, True, 8790.0, "87 90"):
            with self.assertRaises(ports.BadPort, msg=repr(bad)):
                ports.check(bad)
        with self.assertRaises(ports.BadPort) as e:
            ports.check(8765, "config.json port")
        self.assertIn("reserved", str(e.exception))

    def test_only_ascii_digits_and_at_most_five_of_them(self):
        # isdigit() took "²" and int() raised a bare ValueError; 5,000 digits raised too
        for bad in ("8790²", "²", "٨٧٩٠", "８７９０", "+8790", "8790\x00", "9" * 5000, "008790", "1" * 6, "0x22",
                    "8_790", " 8790"):
            with self.assertRaises(ports.BadPort, msg=repr(bad[:20])):
                ports.check(bad)
            self.assertIsNone(ports.saved_port({"port": bad}), repr(bad[:20]))
        self.assertEqual(ports.check("08790"), 8790, "five ASCII digits")
        self.assertEqual(ports.saved_port({"port": "8795"}), 8795)
        self.assertEqual(ports.digits("65535"), 65535)
        self.assertIsNone(ports.digits(8790), "text only")

    def test_a_strange_host_header_port_is_no_port(self):
        from statspad import access
        req = mock.Mock()
        for host, want in (("pc.local:8791", 8791), ("pc.local:²", 0), ("pc.local:" + "9" * 5000, 0),
                           ("[fe80::1]:8792", 8792), ("pc.local:+80", 0)):
            req.host = host
            self.assertEqual(access.host_port(req)[1], want, host[:30])

    def test_a_malformed_port_is_a_clear_message_not_a_traceback(self):
        from statspad import cli
        for bad in ("9" * 5000, "8790²"):
            with tempfile.TemporaryDirectory() as d, \
                    mock.patch.dict(os.environ, {"STATSPAD_DATA": d, "STATSPAD_PORT": bad}), \
                    mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("request made")), \
                    mock.patch.object(cli.shell, "installed", return_value=True), \
                    mock.patch("builtins.print") as pr:
                self.assertEqual(cli.main(["status"]), 2)
                self.assertEqual(cli.main(["--port", bad, "status"]), 2)
            said = " ".join(str(c.args[0]) for c in pr.call_args_list if c.args)
            self.assertIn("port number from 1 to 65535", said)
            self.assertLess(len(said), 600, "the 5,000 digits are not echoed back")

    def test_override_zero_is_refused_before_any_bind(self):
        fb = FakeBind()
        for bad in (0, "0", 8765, 70000):
            with self.assertRaises(ports.PortTaken):
                ports.choose("0.0.0.0", None, bad, sleep=lambda d: None, bind=fb)
        self.assertEqual(fb.asked, [], "nothing bound, not even an OS-picked port")

    def test_statspad_port_0_stops_the_server_and_binds_nothing(self):
        for bad in ("0", "8765", "65536"):
            with mock.patch.dict(os.environ, {"STATSPAD_PORT": bad}), \
                    mock.patch.object(ports, "bind", side_effect=AssertionError("bound")), \
                    mock.patch.object(ports, "choose", side_effect=AssertionError("chose")):
                with self.assertRaises(SystemExit) as e:
                    server.listen({}, False)
            self.assertIn("STATSPAD_PORT", str(e.exception))

    def test_env_and_port_option_follow_the_same_rule(self):
        from statspad import cli
        for bad in ("0", "8765", "70000"):
            with mock.patch("builtins.print"), mock.patch.dict(os.environ, {}):
                self.assertEqual(cli.main(["--port", bad, "status"]), 2, bad)
            with mock.patch("builtins.print"), mock.patch.dict(os.environ, {"STATSPAD_PORT": bad}), \
                    mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("request made")), \
                    mock.patch.object(cli.shell, "installed", return_value=True):
                self.assertEqual(cli.main(["status"]), 2, bad)


class CliPorts(unittest.TestCase):
    """The CLI validates every port it reads and reports the running server apart from the saved preference."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="statspad-cliport-"))
        self.cfg = self.dir / "config.json"
        self.env = mock.patch.dict(os.environ, {"STATSPAD_DATA": str(self.dir), "STATSPAD_CONFIG": str(self.cfg)})
        self.env.start()
        os.environ.pop("STATSPAD_PORT", None)

    def tearDown(self):
        self.env.stop()
        import shutil
        shutil.rmtree(self.dir, True)

    def save_port(self, p):
        self.cfg.write_text(json.dumps({"port": p}), encoding="utf-8")

    def test_shell_status_with_a_saved_8765_makes_no_request(self):
        from statspad import cli
        self.save_port(8765)
        with mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("request made")) as uo, \
                mock.patch("socket.create_connection", side_effect=AssertionError("socket made")), \
                mock.patch.object(cli.shell, "installed", return_value=True), \
                mock.patch("builtins.print") as pr:
            with self.assertRaises(ports.BadPort):
                cli.shell_status()
            self.assertEqual(cli.main(["status"]), 2)
            for cmd in (["start"], ["stop"], ["page", "dashboard"], ["setup"], ["screens"]):
                self.assertEqual(cli.main(cmd), 2, cmd)
        with mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("request made")) as uo2, \
                mock.patch.object(cli.shell, "installed", return_value=False), \
                mock.patch.object(cli, "os_adapter", side_effect=AssertionError("port list read")), \
                mock.patch("builtins.print"):
            for cmd in (["status"], ["open"], ["start"], ["stop"]):         # from source too
                self.assertEqual(cli.main(cmd), 2, cmd)
        uo2.assert_not_called()
        uo.assert_not_called()
        self.assertIn("reserved", " ".join(str(c.args[0]) for c in pr.call_args_list if c.args))

    def test_hello_refuses_8765_itself(self):
        from statspad import cli
        with mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("request made")):
            self.assertRaises(ports.BadPort, cli.hello, 8765)
            self.assertRaises(ports.BadPort, cli.answers, 0)

    def test_runtime_file_round_trip(self):
        self.assertTrue(ports.runtime_write(self.dir, 8795, "dev1", "0.1.0"))
        self.assertEqual(ports.runtime_read(self.dir), {"port": 8795, "pid": os.getpid(), "id": "dev1",
                                                        "version": "0.1.0"})
        ports.runtime_clear(self.dir, pid=os.getpid() + 1)                 # another server's file stays
        self.assertIsNotNone(ports.runtime_read(self.dir))
        ports.runtime_clear(self.dir)
        self.assertIsNone(ports.runtime_read(self.dir))
        for bad in ({"port": 8765, "pid": 5}, {"port": 0, "pid": 5}, {"port": 8790, "pid": 0}, [1], "x"):
            (self.dir / ports.RUNTIME).write_text(json.dumps(bad), encoding="utf-8")
            self.assertIsNone(ports.runtime_read(self.dir), bad)

    def test_port_prefers_the_running_server_over_the_saved_preference(self):
        from statspad import cli
        self.save_port(8790)
        self.assertEqual(cli.port(), 8790)
        ports.runtime_write(self.dir, 8795, "dev1", "0.1.0")               # this process "runs" on 8795
        self.assertEqual(cli.port(), 8795)
        self.assertEqual(cli.saved_port(), 8790)
        with mock.patch.dict(os.environ, {"STATSPAD_PORT": "9001"}):
            self.assertEqual(cli.port(), 9001, "an override is strict")
        with mock.patch("psutil.pid_exists", return_value=False):
            self.assertEqual(cli.port(), 8790, "a server that ended no longer counts")

    def test_status_says_where_it_runs_and_what_is_saved(self):
        from statspad import cli
        self.save_port(8790)
        ports.runtime_write(self.dir, 8795, "dev1", "0.1.0")
        body = {"app": "statspad", "v": "0.1.0", "id": "dev1", "name": "Desk PC", "port": 8795}
        with mock.patch.object(cli, "hello", return_value=body) as h, \
                mock.patch.object(cli.shell, "app_path", return_value="statspad-app.exe"), \
                mock.patch.object(cli.shell.ShellAutostart, "get", return_value=mock.Mock(is_ok=True)), \
                mock.patch.object(cli, "lan_ip", return_value="192.168.1.20"), \
                mock.patch("builtins.print") as pr:
            cli.shell_status()
        out = "\n".join(str(c.args[0]) for c in pr.call_args_list)
        h.assert_called_once_with(8795)
        self.assertIn("Running:    yes, on port 8795 (saved port 8790)", out)
        self.assertIn("Statspad 0.1.0, \"Desk PC\", device id dev1, PID %d" % os.getpid(), out)
        self.assertIn("http://192.168.1.20:8795/", out)
        self.assertEqual(cli.running_lines(8790, None), ["Running:    no (saved port 8790)"])
        self.assertEqual(cli.running_lines(8790, body)[0], "Running:    yes, on port 8790", "no note when they agree")

    def test_port_reset_is_the_way_back_into_the_range(self):
        # a free saved port always wins, so freeing 8790 and restarting kept the OS port
        from statspad import cli
        self.cfg.write_text(json.dumps({"port": 53111, "old_ports": [8790], "theme": "dark"}), encoding="utf-8")
        cfg = json.loads(self.cfg.read_text(encoding="utf-8"))
        real_choose = ports.choose

        def fake(fb):                                       # choose() with a stand-in bind: no real socket
            return mock.patch.object(ports, "choose", lambda host, saved, over: real_choose(
                host, saved, over, sleep=lambda d: None, bind=fb))
        with fake(FakeBind()), mock.patch("builtins.print"):
            self.assertEqual(server.listen(cfg, False)[1], 53111, "before: the free saved port wins")
        with mock.patch("builtins.print") as pr:
            self.assertEqual(cli.main(["port", "reset"]), 0)
        out = " ".join(str(c.args[0]) for c in pr.call_args_list)
        self.assertIn("Forgot port 53111", out)
        after = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertNotIn("port", after)
        self.assertEqual((after["old_ports"], after["theme"]), ([53111, 8790], "dark"), "the rest is kept")
        fb = FakeBind()
        with fake(fb), mock.patch("builtins.print"):
            self.assertEqual(server.listen(after, False)[1], 8790, "the next start is back on 8790")
        self.assertEqual(fb.asked[0], 8790)
        self.assertEqual(json.loads(self.cfg.read_text(encoding="utf-8"))["port"], 8790, "and keeps it")
        # nothing saved, a broken file, a bad word
        self.cfg.write_text("{}", encoding="utf-8")
        with mock.patch("builtins.print") as pr:
            self.assertEqual(cli.main(["port", "reset"]), 0)
        self.assertIn("No port was saved", str(pr.call_args_list[0].args[0]))
        self.cfg.write_text("{not json", encoding="utf-8")
        with mock.patch("builtins.print"):
            self.assertEqual(cli.main(["port", "reset"]), 1)
            self.assertEqual(cli.main(["port", "8790"]), 2)
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), "{not json", "a file it can't read is left alone")

    def test_port_shows_where_it_runs_and_what_is_saved(self):
        from statspad import cli
        self.save_port(53111)
        ports.runtime_write(self.dir, 53111, "dev1", "0.1.0")
        with mock.patch("builtins.print") as pr:
            self.assertEqual(cli.main(["port"]), 0)
        out = [str(c.args[0]) for c in pr.call_args_list]
        self.assertEqual(out, ["Running on: port 53111", "Saved port: 53111"])

    def test_the_admin_key_goes_only_to_this_folders_statspad(self):
        # api() sent the key to whatever answered on the port it worked out
        from statspad import cli
        (self.dir / "pairing.json").write_text(json.dumps({"device": {"id": "mine"}}), encoding="utf-8")
        ports.runtime_write(self.dir, 8795, "mine", "0.1.0")
        for other in ("theirs", None):                      # another Statspad; a program answering without an id
            with Wire(lambda url, h: (200, {}, {"app": "statspad", "id": other} if "/hello" in url
                                      else {"ok": True})) as w, self.assertRaises(cli.ApiError) as e:
                cli.api("GET", "/pc/api/screens")
            self.assertEqual(w.urls(), ["http://127.0.0.1:8795/hello"], other)
            self.assertFalse(w.key_sent(), "the key was never sent")
            self.assertIn("wasn't sent", str(e.exception))
        with Wire(statspad_mine) as w:
            self.assertEqual(cli.api("GET", "/pc/api/screens"), {"ok": True})
        self.assertEqual(w.urls(), ["http://127.0.0.1:8795/hello", "http://127.0.0.1:8795/pc/api/screens"])
        self.assertEqual(w.sent[1][1].get("X-statspad-admin"), Wire.KEY, "this folder's server gets the key")
        # before the first start there is no device id to check against: nothing is sent at all
        (self.dir / "pairing.json").unlink()
        with Wire(statspad_mine) as w, self.assertRaises(cli.ApiError):
            cli.api("GET", "/pc/api/screens")
        self.assertEqual(w.sent, [])

    def test_a_squatter_that_knows_the_device_id_never_gets_the_admin_key(self):
        # /hello gives the device id to anyone: only a server that signs the nonce with the admin key is sent the key
        from statspad import cli
        (self.dir / "pairing.json").write_text(json.dumps({"device": {"id": "mine"}}), encoding="utf-8")
        ports.runtime_write(self.dir, 8795, "mine", "0.1.0")
        for extra in ({}, {"admin_proof": "00" * 32}, {"admin_proof": None}):      # old server; wrong proof; junk
            with Wire(lambda url, h: (200, {}, dict({"app": "statspad", "id": "mine"}, **extra))
                      if "/hello" in url else (200, {}, {"ok": True})) as w, self.assertRaises(cli.ApiError) as e:
                cli.api("GET", "/pc/api/screens")
            self.assertEqual(w.urls(), ["http://127.0.0.1:8795/hello"], extra)
            self.assertFalse(w.key_sent(), "the key was never sent")
            self.assertIn("didn't prove", str(e.exception))

    def test_a_custom_host_is_checked_and_sent_to_at_one_origin(self):
        # with config.json "host" set, hello went to that host and the key to 127.0.0.1
        from statspad import cli
        (self.dir / "pairing.json").write_text(json.dumps({"device": {"id": "mine"}}), encoding="utf-8")
        ports.runtime_write(self.dir, 8795, "mine", "0.1.0")
        for host, want in (("192.168.1.20", "http://192.168.1.20:8795"), ("statspad-pc.lan", "http://statspad-pc.lan:8795"),
                           ("fd00::20", "http://[fd00::20]:8795"), ("0.0.0.0", "http://127.0.0.1:8795"),
                           ("::", "http://127.0.0.1:8795")):
            self.cfg.write_text(json.dumps({"host": host}), encoding="utf-8")
            with Wire(statspad_mine) as w:
                self.assertEqual(cli.api("POST", "/pc/api/x", {"a": 1}), {"ok": True})
            self.assertEqual(w.urls(), [want + "/hello", want + "/pc/api/x"], host)
            self.assertEqual({w.origin(u) for u in w.urls()}, {want}, "one origin for the check and the key")
            self.assertEqual((w.sent[0][1].get("X-statspad-admin"), w.sent[1][1].get("X-statspad-admin")),
                             (None, Wire.KEY), "the key only on the second request")
        # a host that would make a different URL than it says is refused before any request or keychain read
        for bad in ("evil.example/x?", "user@evil.example", "pc.lan:9999", " pc", "", 5):
            self.cfg.write_text(json.dumps({"host": bad}), encoding="utf-8")
            with Wire(statspad_mine) as w:
                if bad == "":                              # empty means the default binding
                    cli.api("GET", "/pc/api/screens")
                    continue
                with self.assertRaises(cli.ApiError):
                    cli.api("GET", "/pc/api/screens")
            self.assertEqual(w.sent, [], repr(bad))
            w.secrets.return_value.get.assert_not_called()

    def test_a_redirect_is_refused_and_the_key_not_resent(self):
        from statspad import cli
        (self.dir / "pairing.json").write_text(json.dumps({"device": {"id": "mine"}}), encoding="utf-8")
        ports.runtime_write(self.dir, 8795, "mine", "0.1.0")
        for code in (301, 302, 303, 307, 308):
            def route(url, h, code=code):
                if "/hello" in url:
                    return statspad_mine(url, h)
                if url.startswith("http://127.0.0.1:8795/pc/"):
                    return code, {"Location": "http://203.0.113.9:8795/steal"}, {}
                return 200, {}, {"ok": True}
            with Wire(route) as w, self.assertRaises(cli.ApiError) as e:
                cli.api("GET", "/pc/api/screens")
            self.assertEqual(w.urls(), ["http://127.0.0.1:8795/hello", "http://127.0.0.1:8795/pc/api/screens"], code)
            self.assertIn("redirect", str(e.exception))
            self.assertNotIn(Wire.KEY, str(e.exception))
        # a /hello that redirects is no answer: nothing follows it and the key isn't read or sent
        with Wire(lambda url, h: (302, {"Location": "http://203.0.113.9:8795/hello"}, {})) as w, \
                self.assertRaises(cli.ApiError):
            cli.api("GET", "/pc/api/screens")
        self.assertEqual(w.urls(), ["http://127.0.0.1:8795/hello"])
        w.secrets.return_value.get.assert_not_called()

    def test_no_proxy_sees_the_admin_key(self):
        from statspad import cli
        (self.dir / "pairing.json").write_text(json.dumps({"device": {"id": "mine"}}), encoding="utf-8")
        ports.runtime_write(self.dir, 8795, "mine", "0.1.0")
        self.cfg.write_text(json.dumps({"host": "192.168.1.20"}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://203.0.113.9:3128", "http_proxy": "http://203.0.113.9:3128",
                                          "NO_PROXY": "", "no_proxy": ""}), Wire(statspad_mine) as w:
            cli.api("GET", "/pc/api/screens")
        self.assertEqual([h for _, _, h in w.sent], ["192.168.1.20:8795"] * 2, "straight to the PC, not the proxy")

    def test_server_writes_and_removes_runtime_json(self):
        import asyncio
        from aiohttp import web
        app = web.Application()
        app["pairing"] = mock.Mock(device={"id": "dev9"})
        server.runtime_attach(app, self.dir, 8797)

        async def cycle():
            for f in app.on_startup:
                await f(app)
            mid = ports.runtime_read(self.dir)
            for f in app.on_cleanup:
                await f(app)
            return mid

        mid = asyncio.run(cycle())
        self.assertEqual((mid["port"], mid["id"], mid["pid"]), (8797, "dev9", os.getpid()))
        self.assertIsNone(ports.runtime_read(self.dir))


if __name__ == "__main__":
    unittest.main()
