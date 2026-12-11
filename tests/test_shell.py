# SPDX-License-Identifier: AGPL-3.0-or-later
"""The installed app's tray app (desktop/) as the server and the CLI see it (statspad/shell.py): the loopback link's
address and token, the stdin "stop now", the hello, the tray program next to the server, "Start at sign-in" through
it, and the CLI commands that hand over to it (start, stop, open, purge, page, path). Nothing here starts the real
tray app, changes the real PATH or opens a browser."""
import io
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from statspad import cli, paths, shell
from tests.test_updates import TOKEN, FakeTray, no_tray


class Env(unittest.TestCase):
    def env(self, url, token=TOKEN):
        return mock.patch.dict(os.environ, {"STATSPAD_SHELL_URL": url, "STATSPAD_SHELL_TOKEN": token})

    def test_only_a_loopback_http_address_counts(self):
        with self.env("http://127.0.0.1:5123"):
            self.assertEqual(shell.url(), "http://127.0.0.1:5123")
            self.assertTrue(shell.active())
        with self.env("http://127.0.0.1:5123/"):
            self.assertEqual(shell.url(), "http://127.0.0.1:5123")
        for bad in ("", "http://localhost:5123", "https://127.0.0.1:5123", "http://192.168.1.2:5123",
                    "http://127.0.0.1", "http://127.0.0.1:99999", "http://u:p@127.0.0.1:5123",
                    "http://127.0.0.1:5123/x", "http://127.0.0.1:5123?x=1", "http://127.0.0.1.evil.example:80",
                    "ftp://127.0.0.1:21"):
            with self.subTest(url=bad), self.env(bad):
                self.assertIsNone(shell.url())
                self.assertFalse(shell.active())

    def test_the_token_is_64_lowercase_hex(self):
        for bad in ("", "ab" * 31, "AB" * 32, "zz" * 32, "ab" * 32 + "a"):
            with self.subTest(token=bad), self.env("http://127.0.0.1:5123", bad):
                self.assertIsNone(shell.token())
                self.assertFalse(shell.active())

    def test_the_token_stays_in_memory_and_children_never_see_it(self):
        """Launch buttons and the AI CLIs inherited STATSPAD_SHELL_TOKEN from the server's environment."""
        import subprocess
        self.addCleanup(setattr, shell, "_LINK", None)
        with self.env("http://127.0.0.1:5123"):
            shell.take()
            self.assertNotIn("STATSPAD_SHELL_TOKEN", os.environ)
            self.assertNotIn("STATSPAD_SHELL_URL", os.environ)
            self.assertEqual((shell.url(), shell.token()), ("http://127.0.0.1:5123", TOKEN), "still usable")
            out = subprocess.run([sys.executable, "-c", "import os; print(repr(os.environ.get('STATSPAD_SHELL_TOKEN'))"
                                  "+ repr(os.environ.get('STATSPAD_SHELL_URL')))"],
                                 capture_output=True, text=True, timeout=60).stdout.strip()
            self.assertEqual(out, "NoneNone")
            from statspad import assistant
            self.assertNotIn("STATSPAD_SHELL_TOKEN", assistant.child_env())

    def test_no_tray_no_call(self):
        with no_tray(), self.assertRaises(shell.ShellError) as cm:
            shell.call("GET", "/update/check")
        self.assertEqual(cm.exception.kind, "unreachable")


class ServerSide(unittest.TestCase):
    def test_closed_stdin_stops_the_server(self):
        stopped = threading.Event()
        shell.watch_stdin(stopped.set, io.BytesIO(b"x\ny"))
        self.assertTrue(stopped.is_set())
        stopped.clear()
        broken = mock.Mock(spec=["read"])
        broken.read.side_effect = OSError("pipe closed")
        shell.watch_stdin(stopped.set, broken)
        self.assertTrue(stopped.is_set(), "a broken pipe is a stop too")

    def test_hello_tells_the_tray_its_port_and_pid(self):
        tray = FakeTray()
        self.addCleanup(tray.close)
        port = tray.httpd.server_address[1]               # it answers on its "own port": the tray stands in
        with tray.env():
            self.assertTrue(shell.hello(port, wait=5))
        self.assertEqual(tray.asked[-1][:2], ("POST", "/hello"))
        self.assertEqual(tray.asked[-1][2]["port"], port)
        self.assertEqual(tray.asked[-1][2]["pid"], os.getpid())

    def test_hello_carries_the_lan_address_only_when_there_is_one(self):
        tray = FakeTray()
        self.addCleanup(tray.close)
        port = tray.httpd.server_address[1]
        with tray.env(), mock.patch("statspad.access.lan_ipv4", return_value=["192.168.1.20", "10.0.0.5"]):
            self.assertTrue(shell.hello(port, wait=5))
        self.assertEqual(tray.asked[-1][2]["address"], "192.168.1.20")
        with tray.env(), mock.patch("statspad.access.lan_ipv4", return_value=[]):
            self.assertTrue(shell.hello(port, wait=5))
        self.assertNotIn("address", tray.asked[-1][2])

    def test_hello_hands_the_owner_token_only_to_the_tray(self):
        tray = FakeTray()
        self.addCleanup(tray.close)
        port = tray.httpd.server_address[1]
        with tray.env():
            self.assertTrue(shell.hello(port, wait=5, owner="ab" * 32))
        self.assertEqual(tray.asked[-1][2]["owner"], "ab" * 32)
        with tray.env():
            self.assertTrue(shell.hello(port, wait=5))
        self.assertNotIn("owner", tray.asked[-1][2])
        with no_tray(), self.assertRaises(shell.ShellError):    # no tray link: call() sends nothing anywhere
            shell.call("POST", "/hello", {"owner": "ab" * 32})

    def test_hello_gives_up_when_the_tray_refuses(self):
        tray = FakeTray()
        self.addCleanup(tray.close)
        with tray.env(token="cd" * 32), mock.patch.object(shell.time, "sleep"), \
                mock.patch("builtins.print"):
            self.assertFalse(shell.hello(tray.httpd.server_address[1], wait=5))
        self.assertEqual(tray.refused, 1 + 3, "the readiness probe of its own port, then three tries")

    def test_attach_does_nothing_from_source(self):
        app = mock.Mock(on_startup=[])
        with no_tray():
            shell.attach(app, 8790)
        self.assertEqual(app.on_startup, [])
        tray = FakeTray()
        self.addCleanup(tray.close)
        with tray.env():
            shell.attach(app, 8790)
        self.assertEqual(len(app.on_startup), 1)


class TrayProgram(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        (self.tmp / "server").mkdir()

    def frozen_in(self, exe):
        return mock.patch.multiple(sys, frozen=True, executable=str(exe), create=True)

    def test_from_source_there_is_none(self):
        self.assertIsNone(shell.app_path())
        self.assertFalse(shell.installed())
        self.assertIsNone(shell.autostart())
        self.assertEqual(shell.run_app(["--quit"]), 2)

    def test_next_to_the_server_folder(self):
        with self.frozen_in(self.tmp / "server" / "statspad.exe"):
            self.assertIsNone(shell.app_path(), "a bare PyInstaller build has no tray app")
            name = "statspad-app.exe" if os.name == "nt" else "statspad-app"
            (self.tmp / name).write_bytes(b"")
            self.assertEqual(shell.app_path(), (self.tmp / name).resolve())
            self.assertTrue(shell.installed())
            self.assertIsInstance(shell.autostart(), shell.ShellAutostart)

    def test_macos_bundle_layout(self):
        res = self.tmp / "Contents" / "Resources" / "server"
        res.mkdir(parents=True)
        (self.tmp / "Contents" / "MacOS").mkdir()
        (self.tmp / "Contents" / "MacOS" / "statspad-app").write_bytes(b"")
        with self.frozen_in(res / "statspad"):
            self.assertEqual(shell.app_path(), (self.tmp / "Contents" / "MacOS" / "statspad-app").resolve())

    def test_autostart_maps_the_tray_apps_exit_codes(self):
        ran = []

        def run(codes):
            def f(args):
                ran.append(args)
                return codes.pop(0)
            return f
        a = shell.ShellAutostart(run([0, 1, 7, 2]))
        self.assertTrue(a.get().is_ok)
        self.assertTrue(a.get().is_absent)
        self.assertTrue(a.get().is_failed)
        self.assertTrue(a.get().is_failed, "couldn't run the tray app: unknown, never 'off'")
        b = shell.ShellAutostart(run([0, 1]))
        self.assertTrue(b.set(True).is_ok)
        self.assertTrue(b.set(False).is_failed)
        self.assertEqual(ran[-2:], [["--autostart", "on"], ["--autostart", "off"]])

    def test_a_test_build_never_starts_at_sign_in_and_leaves_the_real_task_alone(self):
        # the tray app of a local test build says so (STATSPAD_NO_AUTOSTART=1); a terminal command finds its program
        dev = "statspad-dev-app.exe" if os.name == "nt" else "statspad-dev-app"
        with mock.patch.dict(os.environ, {"STATSPAD_NO_AUTOSTART": "1"}):
            self.assertTrue(shell.is_test_build())
            self.assertIsInstance(shell.autostart(), shell.NoAutostart)
        with mock.patch.dict(os.environ, {"STATSPAD_NO_AUTOSTART": ""}), self.frozen_in(self.tmp / "server" / "s.exe"):
            self.assertFalse(shell.is_test_build())
            (self.tmp / dev).write_bytes(b"")
            self.assertTrue(shell.is_test_build(), "found next to the server, without the variable")
            a = shell.autostart()
            self.assertIsInstance(a, shell.NoAutostart)
            self.assertIsInstance(cli.autostart_obj(), shell.NoAutostart)
            self.assertTrue(a.get().is_absent)
            self.assertTrue(a.set(False).is_absent)
            on = a.set(True)
            self.assertTrue(on.is_failed)
            self.assertIn("test build never starts at sign-in", on.reason)
            # status, start and stop never read, run or end the real app's "Statspad" task
            osa = mock.Mock()
            for fn in (osa.task_query, osa.task_end):
                self.assertTrue(cli.task_op(fn).is_absent)
            osa.task_query.assert_not_called()
            osa.task_end.assert_not_called()
            with mock.patch.object(cli, "os_adapter", return_value=osa), mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(cli.autostart_on(), 1)
                self.assertEqual(cli.autostart_off(), 0)
            for name in ("task_create", "task_delete", "task_run", "task_query", "task_end"):
                getattr(osa, name).assert_not_called()

    def test_the_real_app_and_a_copy_from_source_are_not_test_builds(self):
        with mock.patch.dict(os.environ, {"STATSPAD_NO_AUTOSTART": ""}):
            self.assertFalse(shell.is_test_build())
            osa = mock.Mock()
            cli.task_op(osa.task_query)
            osa.task_query.assert_called_once_with(cli.TASK)


class CliUnderTheTray(unittest.TestCase):
    """start/stop/open/purge hand over to the tray app; nothing else is started or killed."""

    def setUp(self):
        self.out, self.runs = [], []
        for p in (mock.patch("builtins.print", side_effect=lambda *a: self.out.append(" ".join(map(str, a)))),
                  mock.patch.object(shell, "installed", return_value=True),
                  mock.patch.object(shell, "app_path", return_value=Path("C:/A/statspad-app.exe")),
                  mock.patch.object(cli, "READY_WAIT", 1), mock.patch.object(cli, "STOP_WAIT", 0),
                  mock.patch.object(cli.time, "sleep")):
            p.start()
            self.addCleanup(p.stop)

    def run_app(self, code=0):
        def f(args, wait=True, timeout=30):
            self.runs.append((args, wait))
            return code
        return mock.patch.object(shell, "run_app", f)

    def test_start_asks_the_tray_app_and_waits_for_the_page(self):
        up = iter([False, True])
        with self.run_app(), mock.patch.object(cli, "answers", lambda p: next(up, True)), \
                mock.patch.object(cli, "shell_status", return_value=0), \
                mock.patch.object(cli, "os_adapter", side_effect=AssertionError("no own process")):
            self.assertEqual(cli.start(), 0)
        self.assertEqual(self.runs, [(["--start"], False)])

    def test_start_reports_a_tray_that_never_serves(self):
        with self.run_app(), mock.patch.object(cli, "answers", return_value=False):
            self.assertEqual(cli.start(), 1)
        self.assertIn("did not answer", "\n".join(self.out))

    def test_start_when_the_tray_cant_run(self):
        with self.run_app(code=2), mock.patch.object(cli, "answers", return_value=False):
            self.assertEqual(cli.start(), 1)
        self.assertIn("Couldn't start", "\n".join(self.out))

    def test_stop_asks_the_tray_app_and_confirms_the_port_is_free(self):
        up = iter([True, False])
        with self.run_app(), mock.patch.object(cli, "answers", lambda p: next(up, False)):
            self.assertEqual(cli.stop(), 0)
        self.assertEqual(self.runs, [(["--stop"], True)])
        self.assertIn("Stopped.", self.out)

    def test_stop_fails_when_it_still_answers(self):
        with self.run_app(), mock.patch.object(cli, "answers", return_value=True):
            self.assertEqual(cli.stop(), 1)
        with self.run_app(code=2), mock.patch.object(cli, "answers", return_value=True):
            self.assertEqual(cli.stop(), 1)

    def test_open_hands_over_to_the_tray_app(self):
        with self.run_app():
            self.assertEqual(cli.open_cmd(), 0)
        self.assertEqual(self.runs, [([], False)])
        with self.run_app(code=2):
            self.assertEqual(cli.open_cmd(), 1)

    def test_purge_quits_the_tray_app(self):
        with tempfile.TemporaryDirectory() as d, self.run_app(), \
                mock.patch.dict(os.environ, {"STATSPAD_DATA": os.path.join(d, "Statspad")}), \
                mock.patch.object(cli, "answers", return_value=False), \
                mock.patch.object(cli, "autostart_obj", return_value=mock.Mock(**{"set.return_value.is_failed": False})), \
                mock.patch("statspad.pairing.Secrets", **{"return_value.forget_all.return_value": ([], [])}):
            self.assertEqual(cli.main(["purge", "--yes"]), 0)
        self.assertIn((["--quit"], True), self.runs)

    def test_update_command_only_explains(self):
        self.assertEqual(cli.update_cmd([]), 0)
        self.assertIn("tray icon", "\n".join(self.out))
        self.assertEqual(cli.update_cmd(["--now"]), 2)


class PageCommand(unittest.TestCase):
    def setUp(self):
        p = mock.patch("builtins.print")
        p.start()
        self.addCleanup(p.stop)

    def test_setup_and_pair_go_through_a_one_time_link(self):
        with mock.patch.object(cli, "setup_link", return_value=0) as link:
            self.assertEqual(cli.page_cmd(["setup"]), 0)
            self.assertEqual(cli.page_cmd(["setup", "--running"]), 0)
            self.assertEqual(cli.page_cmd(["pair"]), 0)
            self.assertEqual(cli.page_cmd(["app"]), 0)
        self.assertEqual(link.call_args_list, [mock.call(clicked=True, note=None),
                                               mock.call(clicked=True, note="running"),
                                               mock.call(clicked=True, note="pair"),
                                               mock.call(clicked=True, page="app")])

    def test_the_app_link_asks_the_server_for_an_app_page_link(self):
        with mock.patch.object(cli, "api", return_value={"url": "http://127.0.0.1:8790/app/open?t=x",
                                                         "expires_in": 120}) as api, \
                mock.patch.dict(os.environ, {"STATSPAD_NO_BROWSER": "1"}):
            self.assertEqual(cli.setup_link(clicked=True, page="app"), 0)
            self.assertEqual(cli.setup_link(clicked=True, note="running", page="app"), 0)
            self.assertEqual(cli.setup_link(clicked=True), 0)
        self.assertEqual(api.call_args_list, [mock.call("POST", "/pc/api/setup/link", {"page": "app"}),
                                              mock.call("POST", "/pc/api/setup/link",
                                                        {"page": "app", "note": "running"}),
                                              mock.call("POST", "/pc/api/setup/link")])

    def test_status_prints_the_health_rows_and_survives_errors(self):
        rows = {"status": "warn", "checks": [
            {"id": "server", "name": "Server", "status": "ok", "detail": "Running on port 8790", "fix": ""},
            {"id": "firewall", "name": "Firewall rule", "status": "warn", "detail": "No inbound rule",
             "fix": "Allow Statspad"},
            {"id": "media", "name": "Media", "status": "ok", "detail": "Off", "fix": "Turn Media on", "off": True}]}
        with mock.patch.object(cli, "api", return_value=rows) as api:
            out = cli.health_lines()
        api.assert_called_once_with("GET", "/pc/api/health")
        self.assertEqual(out[0], "Health:     warnings")
        self.assertIn("WARN", out[2])
        self.assertIn("-> Allow Statspad", out[2])
        self.assertTrue(out[3].strip().startswith("off"))
        self.assertNotIn("->", out[1])
        with mock.patch.object(cli, "api", side_effect=cli.ApiError("Statspad isn't running")):
            self.assertEqual(cli.health_lines(), ["Health:     couldn't check (Statspad isn't running)"])
        with mock.patch.object(cli, "api", return_value=["junk"]):
            self.assertIn("couldn't check", cli.health_lines()[0])

    def test_bad_usage(self):
        for args in ([], ["admin"], ["setup", "--x"], ["dashboard", "http://evil"]):
            self.assertEqual(cli.page_cmd(args), 2, args)

    def test_dashboard_opens_the_app_page_never_the_code_prompt(self):
        """The screens' dashboard (/) asks for a pairing code; this PC must never get one."""
        with mock.patch.object(cli, "setup_link", return_value=0) as link, \
                mock.patch("webbrowser.open", side_effect=AssertionError("never / in the browser")), \
                mock.patch("builtins.print"):
            self.assertEqual(cli.page_cmd(["dashboard"]), 0)
        link.assert_called_once_with(clicked=True, page="app")


class PathCommand(unittest.TestCase):
    D = "C:\\Users\\me\\AppData\\Local\\Statspad\\server"

    def test_add_once_whatever_the_spelling(self):
        self.assertEqual(cli.path_with("", self.D), self.D)
        self.assertEqual(cli.path_with(None, self.D), self.D)
        self.assertEqual(cli.path_with("C:\\a;C:\\b", self.D), "C:\\a;C:\\b;" + self.D)
        if os.name == "nt":
            for there in (self.D.upper(), self.D + "\\", '"%s"' % self.D):
                self.assertEqual(cli.path_with("C:\\a;" + there, self.D), "C:\\a;" + there, there)
        self.assertEqual(cli.path_with("C:\\a;;", self.D), "C:\\a;" + self.D, "empty entries dropped")

    def test_remove_only_ours(self):
        self.assertEqual(cli.path_without("C:\\a;%s;C:\\b;%s" % (self.D, self.D), self.D), "C:\\a;C:\\b")
        self.assertEqual(cli.path_without("C:\\a", self.D), "C:\\a")
        self.assertEqual(cli.path_without("", self.D), "")
        self.assertEqual(cli.path_without("%s\\sub;C:\\a" % self.D, self.D), "%s\\sub;C:\\a" % self.D)

    def test_from_source_or_bad_usage_changes_nothing(self):
        with mock.patch("builtins.print"):
            self.assertEqual(cli.path_cmd([]), 2)
            self.assertEqual(cli.path_cmd(["add", "x"]), 2)
            self.assertEqual(cli.path_cmd(["add"]), 1)              # not frozen

    @unittest.skipUnless(os.name == "nt", "the Windows user PATH")
    def test_installed_writes_the_user_path(self):
        from statspad.platform import windows
        exe = self.D + "\\statspad.exe"
        with mock.patch.multiple(sys, frozen=True, executable=exe, create=True), mock.patch("builtins.print"), \
                mock.patch.object(windows, "user_path", return_value=("C:\\a", 2)), \
                mock.patch.object(windows, "set_user_path") as put:
            self.assertEqual(cli.path_cmd(["add"]), 0)
            put.assert_called_once_with("C:\\a;" + self.D, 2)
            put.reset_mock()
            self.assertEqual(cli.path_cmd(["remove"]), 0)
            put.assert_not_called()                                   # wasn't there: nothing written
        self.assertTrue(paths.frozen() is False)


if __name__ == "__main__":
    unittest.main()
