# SPDX-License-Identifier: AGPL-3.0-or-later
"""The command line and the Windows launcher. Checks the task definition and the command routing only; it never
registers a task, starts a background process or runs the server."""
import asyncio
import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from statspad import cli, paths, platform
from statspad.platform import windows
from tests.helpers import WINDOWS_ONLY

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


class TaskDefinition(unittest.TestCase):
    def setUp(self):
        xml = windows.TASK_XML.format(port=8790, user=windows.xml_escape("PC\\me & you"),
                                      exe=windows.xml_escape("C:\\a<b>\\pythonw.exe"), root=windows.xml_escape("D:\\x y"),
                                      args="-m statspad supervise")
        self.t = ET.fromstring(xml.split("?>", 1)[1])

    def v(self, path):
        return self.t.find(path, NS).text

    def test_runs_hidden_in_the_users_session_at_logon(self):
        self.assertEqual(self.v("t:Principals/t:Principal/t:LogonType"), "InteractiveToken")   # not a service / session 0
        self.assertEqual(self.v("t:Principals/t:Principal/t:RunLevel"), "LeastPrivilege")
        self.assertEqual(self.v("t:Triggers/t:LogonTrigger/t:UserId"), "PC\\me & you")
        self.assertEqual(self.v("t:Triggers/t:LogonTrigger/t:Delay"), "PT15S")
        self.assertTrue(self.v("t:Actions/t:Exec/t:Command").endswith("pythonw.exe"))     # no console window
        self.assertEqual(self.v("t:Actions/t:Exec/t:Arguments"), "-m statspad supervise")

    def test_settings(self):
        s = "t:Settings/t:"
        self.assertEqual(self.v(s + "ExecutionTimeLimit"), "PT0S")
        self.assertEqual(self.v(s + "MultipleInstancesPolicy"), "IgnoreNew")
        self.assertEqual(self.v(s + "DisallowStartIfOnBatteries"), "false")
        self.assertEqual(self.v(s + "StopIfGoingOnBatteries"), "false")
        self.assertEqual(self.v(s + "Priority"), "4")                                       # normal, not the default 7
        self.assertEqual(self.v(s + "RestartOnFailure/t:Interval"), "PT1M")

    def test_own_names_only(self):
        # another app on the same PC keeps its own task, mutex and port
        self.assertEqual(cli.TASK, "Statspad")
        self.assertIn("Statspad", cli.MUTEX)
        self.assertEqual(paths.DEFAULT_PORT, 8790)


class Commands(unittest.TestCase):
    def test_unknown_command(self):
        self.assertEqual(cli.main(["nope"]), 2)
        self.assertEqual(cli.main(["autostart"]), 2)                                       # needs on|off

    def test_no_command_runs_the_server(self):
        with mock.patch.object(cli, "run", return_value=0) as run:
            self.assertEqual(cli.main([]), 0)
        run.assert_called_once()

    def test_version(self):
        self.assertEqual(cli.main(["version"]), 0)


class FakeOS:
    """Stands in for the Windows adapter: a process table, no scheduler, nothing is ever killed for real."""
    def __init__(self, procs, listening=None, stubborn=()):
        self.procs, self.listening, self.killed, self.stubborn = procs, listening, [], set(stubborn)

    def identity(self, pid):
        return self.procs.get(pid)

    def kill_tree(self, pid):
        self.killed.append(pid)
        if pid in self.stubborn:                           # taskkill refused (access denied, ...)
            return False, "ERROR: The process with PID %d could not be terminated. Access is denied." % pid
        self.procs.pop(pid, None)
        if self.listening == pid:
            self.listening = None
        return True, "SUCCESS"

    def listener(self, port):
        return self.listening

    def task_query(self, name):
        return platform.absent()

    def task_end(self, name):
        return platform.absent()


SUP = {"created": 111, "exe": "C:\\py\\pythonw.exe", "cmdline": "pythonw.exe -m statspad supervise"}
SRV = {"created": 222, "exe": "C:\\py\\python.exe", "cmdline": "python.exe -m statspad run"}


class Stop(unittest.TestCase):
    def setUp(self):
        self.pf = Path(tempfile.mkdtemp()) / "statspad.pid"
        self.clock, self.out = [0.0], []

        def sleep(s):
            self.clock[0] += s
        for p in (mock.patch.object(cli, "pidfile", return_value=self.pf),
                  mock.patch.object(cli.time, "sleep", side_effect=sleep),
                  mock.patch.object(cli.time, "monotonic", side_effect=lambda: self.clock[0]),
                  mock.patch("builtins.print", side_effect=lambda *a: self.out.append(" ".join(map(str, a))))):
            p.start()
            self.addCleanup(p.stop)

    def run_stop(self, osa, state, code=0):
        self.pf.write_text(json.dumps(state))
        with mock.patch.object(cli, "os_adapter", return_value=osa):
            self.assertEqual(cli.stop(), code)
        return osa.killed

    def test_suite_ignores_the_callers_statspad_settings(self):
        """A run with STATSPAD_PORT set made this class fail: tests/__init__ clears every STATSPAD_* setting."""
        self.assertEqual(sorted(k for k in os.environ if k.startswith("STATSPAD_")), ["STATSPAD_DATA", "STATSPAD_KEYRING"])
        self.assertEqual(cli.port(), 8790)

    @WINDOWS_ONLY
    def test_failed_kill_is_an_error_and_keeps_the_pid_file(self):
        osa = FakeOS({10: SUP, 11: SRV}, listening=11, stubborn={11})
        self.run_stop(osa, self.state(), code=1)
        text = "\n".join(self.out)
        self.assertNotIn("Stopped", text)
        self.assertIn("Could not stop the server (PID 11)", text)
        self.assertIn("Access is denied", text)
        self.assertIn("Port 8790 is still held by PID 11", text)
        self.assertEqual(json.loads(self.pf.read_text())["server"], {"pid": 11, "created": 222})   # identity kept
        self.assertLessEqual(self.clock[0], cli.STOP_WAIT + 1)                                       # bounded wait

    @WINDOWS_ONLY
    def test_kill_reported_ok_but_process_survives_is_an_error(self):
        osa = FakeOS({10: SUP, 11: SRV}, listening=11)
        osa.kill_tree = lambda pid: (osa.killed.append(pid), (True, "SUCCESS"))[1]   # says yes, ends nothing
        self.run_stop(osa, self.state(), code=1)
        self.assertTrue(self.pf.exists())
        self.assertNotIn("Stopped", "\n".join(self.out))

    @WINDOWS_ONLY
    def test_waits_for_a_slow_exit(self):
        osa = FakeOS({10: SUP, 11: SRV}, listening=11)
        real, self.clock_exit = osa.kill_tree, float("inf")

        def slow(pid):                                     # the server ends only after a few checks
            osa.killed.append(pid)
            if pid == 11:
                self.clock_exit = self.clock[0] + 2
                return True, "SUCCESS"
            return real(pid)
        osa.kill_tree = slow
        ident = osa.identity
        osa.identity = lambda pid: None if pid == 11 and self.clock[0] >= self.clock_exit else ident(pid)
        osa.listener = lambda port: None if self.clock[0] >= self.clock_exit else 11
        self.run_stop(osa, self.state(), code=0)
        self.assertIn("Stopped (PID 10, 11).", self.out)
        self.assertFalse(self.pf.exists())

    def state(self):
        return {"port": 8790, "supervisor": {"pid": 10, "created": 111}, "server": {"pid": 11, "created": 222},
                "since": 0}

    @WINDOWS_ONLY
    def test_kills_its_own_processes(self):
        osa = FakeOS({10: SUP, 11: SRV})
        self.assertEqual(self.run_stop(osa, self.state()), [10, 11])
        self.assertFalse(self.pf.exists())

    def test_reused_pid_is_never_killed(self):
        # both PIDs now belong to programs started later (different creation times)
        osa = FakeOS({10: {"created": 999, "exe": "C:\\Windows\\notepad.exe", "cmdline": "notepad.exe"},
                      11: dict(SRV, created=998)})
        self.assertEqual(self.run_stop(osa, self.state()), [])
        self.assertFalse(self.pf.exists())                          # stale state cleared

    def test_same_time_but_not_statspad_is_never_killed(self):
        osa = FakeOS({10: dict(SUP, cmdline="pythonw.exe other_app.py"), 11: dict(SRV, exe="C:\\x\\node.exe")})
        self.assertEqual(self.run_stop(osa, self.state()), [])

    def test_other_python_in_a_statspad_folder_is_never_killed(self):
        """A sleeper: a python under a statspad venv, same creation time, but not `-m statspad supervise`."""
        sleeper = dict(SUP, exe="C:\\dev\\statspad\\.venv\\Scripts\\python.exe",
                       cmdline='"C:\\dev\\statspad\\.venv\\Scripts\\python.exe" C:\\dev\\statspad\\sleeper.py')
        osa = FakeOS({10: sleeper, 11: dict(SRV, cmdline='python.exe -c "import statspad; run"')})
        self.assertEqual(self.run_stop(osa, self.state()), [])

    def test_role_must_match(self):
        # the supervisor entry pointing at a server process (or the reverse) is not ours
        osa = FakeOS({10: dict(SUP, cmdline="pythonw.exe -m statspad run"),
                      11: dict(SRV, cmdline="python.exe -m statspad supervise")})
        self.assertEqual(self.run_stop(osa, self.state()), [])

    def test_old_pid_file_without_creation_time_is_stale(self):
        osa = FakeOS({10: SUP, 11: SRV})
        self.assertEqual(self.run_stop(osa, {"supervisor": 10, "server": 11}), [])
        self.assertFalse(self.pf.exists())

    def test_status_ignores_a_reused_pid(self):
        self.pf.write_text(json.dumps(self.state()))
        osa = FakeOS({10: dict(SUP, created=5)})
        with mock.patch.object(cli, "os_adapter", return_value=osa):
            self.assertEqual(cli.status(quiet=True), (None, None))


class CommandLine(unittest.TestCase):
    def test_split_like_windows(self):
        self.assertEqual(cli.split_cmdline('"C:\\Program Files\\Py\\pythonw.exe" -m statspad supervise --data '
                                           '"D:\\my data\\sp"'),
                         ["C:\\Program Files\\Py\\pythonw.exe", "-m", "statspad", "supervise", "--data", "D:\\my data\\sp"])
        self.assertEqual(cli.split_cmdline('a\\\\"b c" d\\e "x\\"y"'), ['a\\b c', 'd\\e', 'x"y'])
        self.assertEqual(cli.split_cmdline('  a   ""  b '), ["a", "", "b"])

    @WINDOWS_ONLY
    def test_runs_statspad(self):
        yes = [("pythonw.exe -m statspad supervise", "supervise"),
               ('"C:\\Py 3\\pythonw.exe" -m statspad supervise --data "D:\\x y"', "supervise"),
               ("python.exe -m statspad --data D:\\x --port=8791 supervise", "supervise"),
               ("python.exe -X utf8 -u -m statspad run", "run"),
               ("python.exe C:\\v\\Scripts\\statspad-script.py run", "run"),
               ("python.exe C:\\v\\Scripts\\statspad.exe supervise", "supervise")]
        for line, cmd in yes:
            self.assertTrue(cli.runs_statspad(cli.split_cmdline(line), cmd), line)
        no = [("python.exe C:\\statspad\\sleeper.py supervise", "supervise"),
              ("python.exe -m statspad_evil supervise", "supervise"),
              ("python.exe -m statspad.server run", "run"),
              ('python.exe -c "import statspad" supervise', "supervise"),
              ("python.exe -m statspad run", "supervise"),
              ("python.exe -m statspad", "run"),
              ("python.exe -m statspad --data", "run"),
              ("node.exe -m statspad supervise", "supervise"),
              ("C:\\statspad\\python-evil.exe", "run"), ("", "run")]
        for line, cmd in no:
            self.assertFalse(cli.runs_statspad(cli.split_cmdline(line), cmd), line)


class LaunchOS(FakeOS):
    """Adds a fake scheduler/launcher. `boot` is what appears once launched: a process table and a listener."""
    def __init__(self, task=False, run_code=0, boot=None, listening=None):
        super().__init__({}, None)
        self.task, self.run_code, self.boot, self.later = task, run_code, boot or {}, listening
        self.launched = []

    def task_query(self, name):
        return platform.ok("Ready") if self.task else platform.absent()

    def task_run(self, name):
        self.launched.append("task")
        if self.run_code == 0:
            self._boot()
            return platform.ok("Running")
        return platform.failed("Task Scheduler didn't start the task: ERROR: access denied")

    def statspad_cmd(self, windowless=False):
        return ["pythonw.exe" if windowless else "python.exe", "-m", "statspad"]

    def spawn_detached(self, cmd, cwd):
        self.launched.append(cmd)
        self._boot()

    def _boot(self):
        self.procs.update(self.boot)
        self.listening = self.later


class Start(unittest.TestCase):
    def setUp(self):
        self.pf = Path(tempfile.mkdtemp()) / "statspad.pid"
        self.pf.write_text(json.dumps({"port": 8790, "supervisor": {"pid": 10, "created": 111},
                                       "server": {"pid": 11, "created": 222}}))
        self.out = []
        self.clock = [1000.0]                              # a fake monotonic clock that only sleep() moves

        def sleep(s):
            self.clock[0] += s
        for p in (mock.patch.object(cli, "pidfile", return_value=self.pf),
                  mock.patch.object(cli.time, "sleep", side_effect=sleep),
                  mock.patch.object(cli.time, "monotonic", side_effect=lambda: self.clock[0]),
                  mock.patch.object(cli.paths, "data_dir", return_value=self.pf.parent),
                  mock.patch("builtins.print", side_effect=lambda *a: self.out.append(" ".join(map(str, a))))):
            p.start()
            self.addCleanup(p.stop)

    def start(self, osa, answers=True):
        with mock.patch.object(cli, "os_adapter", return_value=osa), \
                mock.patch.object(cli, "answers", return_value=answers):
            return cli.start()

    @WINDOWS_ONLY
    def test_started_only_when_the_server_answers(self):
        osa = LaunchOS(boot={10: SUP, 11: SRV}, listening=11)
        self.assertEqual(self.start(osa), 0)
        self.assertIn("Started.", self.out)

    def test_failed_task_launch_is_an_error(self):
        osa = LaunchOS(task=True, run_code=1)
        self.assertEqual(self.start(osa), 1)
        self.assertNotIn("Started.", self.out)
        self.assertIn("access denied", "\n".join(self.out))

    def test_no_listener_is_an_error(self):
        osa = LaunchOS(boot={10: SUP}, listening=None)
        self.assertEqual(self.start(osa), 1)
        self.assertNotIn("Started.", self.out)
        self.assertIn("did not start", "\n".join(self.out))

    def test_port_taken_by_something_else_is_an_error(self):
        osa = LaunchOS(boot={10: SUP, 11: SRV}, listening=11)
        self.assertEqual(self.start(osa, answers=False), 1)
        self.assertNotIn("Started.", self.out)

    @WINDOWS_ONLY
    def test_existing_supervisor_without_a_listener_is_an_error(self):
        """A retried `start` that finds our supervisor alive must not exit 0 unless the server answers."""
        osa = LaunchOS(boot={10: SUP}, listening=None)
        osa._boot()                                        # already running before this `start`
        self.assertEqual(self.start(osa), 1)
        self.assertEqual(osa.launched, [])                 # nothing launched twice
        text = "\n".join(self.out)
        self.assertIn("nothing is listening", text)
        self.assertNotIn("Running.", self.out)
        self.assertGreaterEqual(self.clock[0] - 1000.0, cli.READY_WAIT)   # waited the full, bounded deadline
        self.assertLess(self.clock[0] - 1000.0, cli.READY_WAIT + 1)

    @WINDOWS_ONLY
    def test_existing_supervisor_answering_is_ok(self):
        osa = LaunchOS(boot={10: SUP, 11: SRV}, listening=11)
        osa._boot()
        self.assertEqual(self.start(osa), 0)
        self.assertIn("Running.", self.out)
        self.assertEqual(osa.launched, [])

    @WINDOWS_ONLY
    def test_existing_supervisor_with_a_foreign_page_is_an_error(self):
        osa = LaunchOS(boot={10: SUP, 11: SRV}, listening=11)
        osa._boot()
        self.assertEqual(self.start(osa, answers=False), 1)
        self.assertIn("not with the Statspad page", "\n".join(self.out))


class TaskOS(FakeOS):
    def __init__(self):
        super().__init__({})
        self.created = None

    def task_xml(self, port, workdir, args):
        return {"port": port, "workdir": workdir, "args": args}

    def task_create(self, name, xml):
        self.created = (name, xml)
        return platform.ok("Ready")


ENV_KEYS = [p + k for p in ("STATSPAD_", "DECK_") for k in ("DATA", "CONFIG", "PORT", "TOKEN")]


class Autostart(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        p = mock.patch.dict(os.environ, {})
        p.start()
        self.addCleanup(p.stop)
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        os.environ["STATSPAD_DATA"] = str(self.d / "data folder")
        for p in (mock.patch("builtins.print"),):
            p.start()
            self.addCleanup(p.stop)

    def on(self):
        osa = TaskOS()
        with mock.patch.object(cli, "os_adapter", return_value=osa):
            code = cli.main(["autostart", "on"])
        return code, osa.created

    @WINDOWS_ONLY
    def test_task_pins_the_data_folder(self):
        code, (name, t) = self.on()
        self.assertEqual((code, name), (0, "Statspad"))
        self.assertEqual(t["args"], ["-m", "statspad", "supervise", "--data", str((self.d / "data folder").resolve())])

    @WINDOWS_ONLY
    def test_task_carries_config_and_port_overrides(self):
        cfg = self.d / "other.json"
        cfg.write_text('{"port": 8791}')
        os.environ["STATSPAD_CONFIG"] = str(cfg)
        os.environ["STATSPAD_PORT"] = "8795"
        code, (name, t) = self.on()
        self.assertEqual(code, 0)
        self.assertEqual(t["args"][5:], ["--config", str(cfg.resolve()), "--port", "8795"])
        self.assertEqual(t["port"], 8795)

    def test_flags_set_the_environment(self):
        self.assertEqual(cli.take_options(["--port", "8796", "status", "--data=" + str(self.d)]), ["status"])
        self.assertEqual(paths.env("PORT"), "8796")
        self.assertEqual(paths.data_dir(), self.d)
        self.assertEqual(cli.main(["--port", "99999", "status"]), 2)
        self.assertEqual(cli.main(["status", "--config"]), 2)

    @unittest.skipUnless(os.name == "nt", "Windows adapter")
    def test_task_command_line_quotes_paths(self):
        with mock.patch.object(windows, "current_user", return_value="PC\\me"):
            xml = windows.task_xml(8790, "D:\\x y", ["-m", "statspad", "supervise", "--data", "C:\\a b & c\\"])
        t = ET.fromstring(xml.split("?>", 1)[1])
        self.assertEqual(t.find("t:Actions/t:Exec/t:Arguments", NS).text,
                         '-m statspad supervise --data "C:\\a b & c\\\\"')


class PairCommand(unittest.TestCase):
    """`statspad pair` against a fake API: the PC person's answer decides, and nobody at the keyboard means no."""
    LINK = "http://192.168.1.2:8790/p#t=AbCdEfGhIjKlMnOpQrStUv&n=statspad-pc.local&id=0123456789abcdef"

    def run_pair(self, answer, args=(), joined=None, polls=None):
        """polls: the pending answers in turn (the last one repeats); by default one request of offer "o1"."""
        calls, self.qr = [], mock.Mock()
        offers = iter(["o1", "o2", "o3"])
        if polls is None:
            q = {"id": "abc", "name": "iPad", "ip": "192.168.1.30", "check": "4821", "age": 1, "offer": "o1"}
            polls = [{"pending": [], "joined": joined, "offer": "o1"}] if joined else \
                [{"pending": [q], "joined": [], "offer": None}]
        polls = list(polls)

        def api(method, path, body=None):
            calls.append((method, path, body))
            if path == "/pc/api/pair/start":
                return {"code": "123456", "expires_in": 600, "link": self.LINK, "ask_first": False, "first": False,
                        "offer": next(offers), "approve": body["approve"],
                        "urls": ["http://192.168.1.2:8790/p", "http://statspad-pc.local:8790/p"]}
            if path.startswith("/pc/api/pair/pending?"):
                return polls.pop(0) if len(polls) > 1 else polls[0]
            if path == "/pc/api/pair/decide":
                if getattr(self, "decide_error", None):
                    raise self.decide_error
                return {"screen": {"id": "s1", "name": "iPad", "perms": body["perms"] or ["view", "media"]}
                        if body["approve"] else None}
            if path in ("/pc/api/pair/dismiss", "/pc/api/pair/stop"):
                return {"ok": True}

        self.asked = mock.Mock(return_value=answer)
        with mock.patch.object(cli, "api", api), mock.patch.object(cli, "ask", self.asked), \
                mock.patch.object(cli, "show_qr", self.qr), mock.patch("builtins.print"), \
                mock.patch.object(cli.time, "sleep"):
            code = cli.main(["pair"] + list(args))
        self.calls = calls
        return code, [c for c in calls if c[1] == "/pc/api/pair/decide"]

    def test_the_qr_is_the_one_time_link(self):
        self.run_pair("y")
        self.qr.assert_called_once_with(self.LINK)

    def test_it_joins_the_live_offer_and_leaves_it_on_exit(self):
        self.run_pair("y")
        start = [c for c in self.calls if c[1] == "/pc/api/pair/start"][0]
        view = start[2]["view"]
        self.assertEqual((start[2]["fresh"], start[2]["approve"]), (False, False))    # never cancels setup's QR
        self.assertIn("view=%s&offer=o1" % view, [c for c in self.calls if "pending" in c[1]][0][1])
        self.assertEqual(self.calls[-1], ("POST", "/pc/api/pair/stop", {"view": view}))

    def test_paired_by_link_needs_no_answer(self):
        j = [{"id": "s9", "name": "Pixel 8", "ip": "192.168.1.52", "at": 1, "offer": "o1"}]
        code, decided = self.run_pair("n", joined=j)
        self.assertEqual((code, decided), (0, []))
        self.assertIn(("POST", "/pc/api/pair/dismiss", {"id": "s9"}), self.calls)   # shown here, so not shown twice

    def test_an_older_pairing_is_not_this_one(self):
        """A "paired · Undo" notice from an earlier offer (setup, the app, an earlier run) isn't claimed,
        dismissed or reported here; neither is a request made with another view's offer."""
        old = {"id": "s8", "name": "Old tablet", "ip": "192.168.1.51", "at": 1, "offer": "o0"}
        other = {"id": "zzz", "name": "Phone", "ip": "192.168.1.9", "check": "1111", "age": 1, "offer": "o0"}
        new = dict(old, id="s9", name="Pixel 8", offer="o1")
        code, decided = self.run_pair("y", polls=[{"pending": [other], "joined": [old], "offer": "o1"},
                                                  {"pending": [other], "joined": [old, new], "offer": None}])
        self.assertEqual((code, decided), (0, []))
        dismissed = [c[2]["id"] for c in self.calls if c[1] == "/pc/api/pair/dismiss"]
        self.assertEqual(dismissed, ["s9"])

    def test_a_new_link_elsewhere_is_shown_here_too(self):
        q = {"id": "abc", "name": "iPad", "ip": "192.168.1.30", "check": "4821", "age": 1, "offer": "o2"}
        code, decided = self.run_pair("y", polls=[{"pending": [], "joined": [], "offer": "oX"},
                                                  {"pending": [q], "joined": [], "offer": "o2"}])
        self.assertEqual((code, len(decided)), (0, 1))
        self.assertEqual(self.qr.call_count, 2)

    def test_with_permissions_a_link_pairing_waits_for_the_answer(self):
        """With permissions given, a one-tap link pairing would get view and media only; the CLI asks the
        server to hold it for a decision here."""
        self.run_pair("y", ["view,media", "macros"])
        start = [c for c in self.calls if c[1] == "/pc/api/pair/start"][0]
        self.assertIs(start[2]["approve"], True)
        self.assertEqual(start[2]["perms"], ["view", "media", "macros"])   # on the offer: setup and the app grant them
        self.run_pair("y")
        self.assertNotIn("perms", [c for c in self.calls if c[1] == "/pc/api/pair/start"][0][2])

    def test_a_decision_in_setup_or_the_app_is_reported_here(self):
        """Approved in setup, the terminal kept waiting."""
        s = {"id": "s7", "name": "iPad", "perms": ["view", "remote"]}
        for d, want in (({"request": "abc", "offer": "o1", "status": "approved", "screen": s, "at": 1}, 0),
                        ({"request": "abc", "offer": "o1", "status": "denied", "screen": None, "at": 1}, 1)):
            old = dict(d, offer="o0")
            code, decided = self.run_pair("y", ["view", "remote"], polls=[
                {"pending": [], "joined": [], "offer": "o1", "decided": [old]},
                {"pending": [], "joined": [], "offer": "o1", "decided": [old, d]}])
            self.assertEqual((code, decided), (want, []), d["status"])

    def test_it_grants_exactly_what_the_prompt_showed(self):
        """The prompt showed the request's list, the answer sent the run's own."""
        q = {"id": "abc", "name": "iPad", "ip": "192.168.1.30", "check": "4821", "age": 1, "offer": "o1",
             "perms": ["view", "remote"]}
        code, [(_, _, body)] = self.run_pair("y", ["view"], polls=[{"pending": [q], "joined": [], "offer": "o1"}])
        self.assertEqual((code, body["perms"]), (0, ["view", "remote"]))
        self.assertIn(mock.call("Allow it (view, remote)? [y/N] "), self.asked.call_args_list)

    def test_an_approval_error_is_shown_not_retried(self):
        """A full PC after Approve was swallowed and the question asked again."""
        q = {"id": "abc", "name": "iPad", "ip": "192.168.1.30", "check": "4821", "age": 1, "offer": "o1"}
        s = {"id": "s7", "name": "iPad", "perms": ["view", "media"]}
        polls = [{"pending": [q], "joined": [], "offer": "o1"},
                 {"pending": [], "joined": [], "offer": "o1", "decided": [{"offer": "o1", "screen": s}]}]
        for status, want in ((400, 1), (404, 0)):      # 404: approved in setup meanwhile, which `decided` reports
            self.decide_error = cli.ApiError("This PC has too many paired screens.", status)
            code, decided = self.run_pair("y", polls=polls)
            self.assertEqual((code, len(decided)), (want, 1), status)
        self.decide_error = None

    def test_approve(self):
        code, [(_, _, body)] = self.run_pair("y", ["view,media", "macros"])
        self.assertEqual((code, body), (0, {"id": "abc", "approve": True, "perms": ["view", "media", "macros"]}))

    def test_anything_else_denies(self):
        for answer in ("", "n", "yes please"):
            code, [(_, _, body)] = self.run_pair(answer)
            self.assertEqual((code, body["approve"]), (1, False))

    def test_no_terminal_never_approves(self):
        with mock.patch.object(cli.sys, "stdin", None):
            self.assertEqual(cli.ask("Allow? "), "")

    def test_server_not_running(self):
        d = Path(tempfile.mkdtemp())
        with mock.patch.object(cli, "port", return_value=1), mock.patch.object(cli.paths, "data_dir", return_value=d), \
                mock.patch("builtins.print") as p:
            self.assertEqual(cli.main(["screens"]), 1)
        self.assertIn("isn't running", str(p.call_args[0][0]))

    def test_screen_commands_usage(self):
        with mock.patch("builtins.print"):
            self.assertEqual(cli.main(["revoke"]), 2)
            self.assertEqual(cli.main(["allow", "s1"]), 2)


class RelativePaths(unittest.TestCase):
    def test_relative_data_and_config_mean_the_same_folder_in_parent_supervisor_and_server(self):
        """`statspad --data proof-relative start` ended up in proof-relative/proof-relative, because the
        supervisor and server start inside the data folder and got the relative path through the env."""
        base = Path(tempfile.mkdtemp()).resolve()
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        with mock.patch.dict(os.environ, {}):
            os.environ.pop("STATSPAD_DATA", None)
            os.chdir(base)
            # the parent: the user's command line
            cli.take_options(["--data", "proof-relative", "--config", "cfg/c.json", "start"])
            want_data, want_cfg = base / "proof-relative", base / "cfg" / "c.json"
            self.assertEqual(paths.data_dir(), want_data)
            self.assertEqual(paths.config_path(), want_cfg)
            launched = {}

            class OS:
                def spawn_detached(self, cmd, cwd):
                    launched["supervisor"] = (Path(cwd), dict(os.environ))

                def spawn_hidden(self, cmd, cwd, env):
                    launched["server"] = (Path(cwd), dict(env))
            OS().spawn_detached(["supervise"], paths.data_dir())             # what start() hands over
            sup_cwd, sup_env = launched["supervisor"]
            sup_cwd.mkdir(parents=True, exist_ok=True)
            # the supervisor: starts in the data folder with the parent's env, runs cli.main(["supervise"]) first
            with mock.patch.dict(os.environ, sup_env, clear=True):
                os.chdir(sup_cwd)
                cli.take_options(["supervise"])
                self.assertEqual(paths.data_dir().resolve(), want_data)
                OS().spawn_hidden(["run"], paths.data_dir(), dict(os.environ))
                srv_cwd, srv_env = launched["server"]
            # the server: in the data folder too, with the supervisor's env
            with mock.patch.dict(os.environ, srv_env, clear=True):
                os.chdir(srv_cwd)
                cli.take_options(["run"])
                self.assertEqual(paths.data_dir().resolve(), want_data)
                self.assertEqual(paths.config_path().resolve(), want_cfg)
                self.assertFalse((want_data / "proof-relative").exists())
        # an env var set by hand, not through --data, is pinned the same way
        with mock.patch.dict(os.environ, {"STATSPAD_DATA": "rel2"}):
            os.chdir(base)
            cli.pin_paths()
            self.assertEqual(os.environ["STATSPAD_DATA"], str(base / "rel2"))


class Announce(unittest.IsolatedAsyncioTestCase):
    async def test_registers_and_withdraws(self):
        from statspad import discovery
        zc = mock.MagicMock()
        zc.async_register_service = mock.AsyncMock()
        zc.async_unregister_service = mock.AsyncMock()
        zc.async_close = mock.AsyncMock()
        app = {"rt": {"port": 8790}, "mdns_host": "statspad-test.local",
               "pairing": mock.Mock(device={"id": "abc123", "name": "Test PC"})}
        with mock.patch("zeroconf.asyncio.AsyncZeroconf", return_value=zc), \
                mock.patch.object(discovery.access, "lan_ipv4", return_value=["192.168.1.2"]), \
                mock.patch("builtins.print"):
            gen = discovery.announce(app)
            await gen.__anext__()
            info = zc.async_register_service.call_args[0][0]
            self.assertEqual(info.type, "_statspad._tcp.local.")
            self.assertEqual(info.server, "statspad-test.local.")
            self.assertEqual(info.port, 8790)
            self.assertEqual(info.properties[b"id"], b"abc123")
            self.assertTrue(app["rt"]["mdns"]["ok"])
            with self.assertRaises(StopAsyncIteration):
                await gen.__anext__()                               # the server stops
        zc.async_unregister_service.assert_awaited_once()
        zc.async_close.assert_awaited_once()

    async def test_starts_without_a_lan_address_and_registers_when_one_appears(self):
        """A PC that starts before its network is up still gets announced."""
        from statspad import discovery
        zc = mock.MagicMock()
        for f in ("async_register_service", "async_update_service", "async_unregister_service", "async_close"):
            setattr(zc, f, mock.AsyncMock())
        app = {"rt": {"port": 8790}, "mdns_host": "statspad-test.local",
               "pairing": mock.Mock(device={"id": "abc123", "name": "Test PC"})}
        ips = []
        with mock.patch("zeroconf.asyncio.AsyncZeroconf", return_value=zc), \
                mock.patch.object(discovery.access, "lan_ipv4", side_effect=lambda: list(ips)), \
                mock.patch.object(discovery, "RECHECK", 0.01), mock.patch("builtins.print"):
            gen = discovery.announce(app)
            await gen.__anext__()
            self.assertFalse(app["rt"]["mdns"]["ok"])
            zc.async_register_service.assert_not_awaited()
            ips.append("192.168.1.9")                                   # the network comes up
            for _ in range(200):
                if zc.async_register_service.await_count:
                    break
                await asyncio.sleep(0.01)
            info = zc.async_register_service.call_args[0][0]
            self.assertEqual(info.parsed_addresses(), ["192.168.1.9"])
            self.assertEqual(app["rt"]["mdns"]["ips"], ["192.168.1.9"])
            ips[0] = "192.168.1.10"                                     # and later changes: an update, not a 2nd record
            for _ in range(200):
                if zc.async_update_service.await_count:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(zc.async_register_service.await_count, 1)
            self.assertEqual(zc.async_update_service.call_args[0][0].parsed_addresses(), ["192.168.1.10"])
            with self.assertRaises(StopAsyncIteration):
                await gen.__anext__()
        zc.async_unregister_service.assert_awaited_once()
        zc.async_close.assert_awaited_once()


class Answers(unittest.TestCase):
    def serve(self, body):
        import http.server
        import threading

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        s = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        return s.server_address[1]

    def test_only_this_statspad_counts(self):
        data = Path(tempfile.mkdtemp())
        with mock.patch.object(cli, "_config", return_value={}), \
                mock.patch.object(cli.paths, "data_dir", return_value=data):
            self.assertTrue(cli.answers(self.serve(b'{"app": "statspad", "id": "abc"}')))   # no id saved yet
            self.assertFalse(cli.answers(self.serve(b"<html><title>Statspad</title>")))      # not JSON
            self.assertFalse(cli.answers(self.serve(b'{"app": "other"}')))
            (data / "pairing.json").write_text('{"device": {"id": "abc"}}', encoding="utf-8")
            self.assertTrue(cli.answers(self.serve(b'{"app": "statspad", "id": "abc"}')))
            self.assertFalse(cli.answers(self.serve(b'{"app": "statspad", "id": "zzz"}')))  # another install


class Identity(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows adapter")
    def test_reads_this_process(self):
        i = windows.identity(os.getpid())                           # read-only; touches no other process
        self.assertTrue(i["created"] > 0)
        self.assertTrue(os.path.basename(i["exe"]).lower().startswith("python"))
        self.assertIn("python", i["cmdline"].lower())
        self.assertEqual(windows.identity(os.getpid())["created"], i["created"])
        argv = cli.split_cmdline(i["cmdline"])                      # the real command line parses as expected
        self.assertTrue(os.path.basename(argv[0]).lower().startswith("python"))
        self.assertIn("unittest", argv)
        self.assertFalse(cli.runs_statspad(argv, "supervise"))     # this test run is not our supervisor


class Paths(unittest.TestCase):
    def test_env_overrides_and_old_names(self):
        d = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"STATSPAD_DATA": d}, clear=False):
            for k in ("STATSPAD_CONFIG", "DECK_CONFIG"):
                os.environ.pop(k, None)
            self.assertEqual(paths.data_dir(), Path(d))
            self.assertEqual(paths.config_path(), Path(d) / "config.json")
        with mock.patch.dict(os.environ, {"DECK_PORT": "8799"}, clear=False):
            os.environ.pop("STATSPAD_PORT", None)
            self.assertEqual(paths.env("PORT"), "8799")                                    # older name still works

    def test_page_and_example_config_are_found(self):
        self.assertTrue((paths.web_dir() / "index.html").is_file())
        self.assertTrue(paths.EXAMPLE_CONFIG.is_file())

    def test_default_data_folder_is_per_user_not_next_to_the_code(self):
        d = paths.default_data_dir()
        self.assertIn("statspad", str(d).lower())
        self.assertNotEqual(d.resolve(), paths.PACKAGE)


if __name__ == "__main__":
    unittest.main()
