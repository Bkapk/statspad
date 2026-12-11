# SPDX-License-Identifier: AGPL-3.0-or-later
"""No success after a failure. Every autostart and background-task operation returns ok, absent
(verified not there) or failed(reason); a denial, a timeout, unparseable output or an unexpected exit code is failed,
never absent, and only ok/absent lead to deleting anything or reporting success (statspad.platform.Op).

Table-driven, on both platforms: for each operation, each fault is injected into that operation's command, and the
test checks that the failure is reported and nothing is deleted, through the adapter, the CLI (exit 1) and the setup
API (HTTP 502 with the reason). schtasks, PowerShell, netstat and launchctl are stand-ins with state: nothing here
touches Task Scheduler or launchd for real.
Run: .venv\\Scripts\\python -m unittest -v tests.test_task_results"""
import contextlib
import io
import json
import os
import socket
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import psutil

from statspad import cli, platform
from statspad.platform import macos, windows
from tests.test_platform import Launchd, on_mac
from tests.test_setup import Base
from tests.helpers import WINDOWS_ONLY

FAULTS = {
    "denied": (1, "", "ERROR: Access is denied."),
    "timeout": subprocess.TimeoutExpired(["x"], 20),
    "garbage": (0, "\x00� ### not what this command prints ###", ""),
    "nonzero": (5, "", ""),
}


def _answer(**change):
    """A Get-ScheduledTask JSON line for a Ready task with OLD_DEF, with fields replaced."""
    d = {"State": "Ready", "Actions": [{"Kind": "MSFT_TaskExecAction", "Execute": "C:\\py\\pythonw.exe",
                                         "Arguments": "-m statspad supervise --data D:\\d", "WorkingDirectory": "D:\\d"}],
         "Triggers": [{"Kind": "MSFT_TaskLogonTrigger", "UserId": "PC\\user", "Delay": "PT15S", "Enabled": True}]}
    d.update(change)
    return (0, json.dumps(d) + "\n", "")


# read-back rows that parse as JSON but aren't task rows (one of them gave HTTP 500)
MALFORMED_ROWS = {
    "null action": dict(Actions=[None]),
    "text action": dict(Actions=["C:\\py\\pythonw.exe"]),
    "number field": dict(Actions=[{"Kind": "MSFT_TaskExecAction", "Execute": 5}]),
    "list field": dict(Triggers=[{"Kind": "MSFT_TaskLogonTrigger", "UserId": ["PC\\user"]}]),
    "Enabled as text": dict(Triggers=[{"Kind": "MSFT_TaskLogonTrigger", "Enabled": "true"}]),
    "null trigger": dict(Triggers=[None]),
}


OLD_DEF = {"exe": "C:\\old\\pythonw.exe", "args": "-m statspad supervise --data C:\\old", "workdir": "C:\\old",
           "user": "PC\\user", "delay": "PT15S"}
TASK_XML = windows.TASK_XML.format(port=8790, user="PC\\user", exe="C:\\py\\pythonw.exe",
                                   args="-m statspad supervise --data D:\\d", root="D:\\d")


class Scheduler:
    """PowerShell (Get-ScheduledTask, Register-ScheduledTask) and schtasks as windows.RUN, around one task: its state
    (None: no task) and its definition (an existing task starts with OLD_DEF). Commands that succeed change them as
    Task Scheduler would; a faulted command answers its fault and changes nothing. `calls` lists what ran: query,
    register, /delete, /end, /run."""

    def __init__(self, state=None, stuck=False, **faults):
        self.state, self.stuck, self.faults, self.calls = state, stuck, faults, []
        self.definition = dict(OLD_DEF) if state else None
        self.clock = [0.0]                                   # windows._clock / _sleep: polling costs no real time

    @staticmethod
    def key(cmd):
        if os.path.basename(cmd[0]).lower().startswith("powershell"):
            return "register" if "Register-ScheduledTask" in cmd[-1] else "query"
        return cmd[1].lower()

    def info(self):
        d = self.definition
        return {"State": self.state,
                "Actions": [{"Kind": "MSFT_TaskExecAction", "Execute": d["exe"], "Arguments": d["args"],
                             "WorkingDirectory": d["workdir"]}],
                "Triggers": [{"Kind": "MSFT_TaskLogonTrigger", "UserId": d["user"], "Delay": d["delay"],
                              "Enabled": True}]}

    def __call__(self, cmd, **kw):
        k = self.key(cmd)
        self.calls.append(k)
        if k in self.faults:
            f = self.faults[k]
            if isinstance(f, BaseException):
                raise f
            return subprocess.CompletedProcess(cmd, *f)
        if k == "query":
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.info()) + "\n" if self.state else
                                               "ERR ObjectNotFound\n", "")
        if k == "register":                                 # reads the XML file the way Register-ScheduledTask does
            path = cmd[-1].split("-LiteralPath '", 1)[1].split("'", 1)[0].replace("''", "'")
            self.definition = windows._wanted(Path(path).read_text(encoding="utf-16"))
            self.state = self.state or "Ready"
            return subprocess.CompletedProcess(cmd, 0, "REGISTERED\n", "")
        if self.state is None:
            return subprocess.CompletedProcess(cmd, 1, "", "ERROR: The system cannot find the file specified.")
        if not (self.stuck and k == "/end"):               # stuck: /End says SUCCESS, the state doesn't move
            self.state = {"/delete": None, "/end": "Ready", "/run": "Running"}[k]
        return subprocess.CompletedProcess(cmd, 0, "SUCCESS", "")

    def patches(self):
        return [mock.patch.object(windows, "RUN", self),
                mock.patch.object(windows, "_clock", lambda: self.clock[0]),
                mock.patch.object(windows, "_sleep", lambda s: self.clock.__setitem__(0, self.clock[0] + s))]


# operation -> (the task's state before, the adapter call, the command it runs)
WIN_OPS = {
    "query": ("Ready", lambda: windows.task_query("Statspad"), "query"),
    "create": (None, lambda: windows.task_create("Statspad", TASK_XML), "register"),
    "delete": ("Ready", lambda: windows.task_delete("Statspad"), "/delete"),
    "end": ("Running", lambda: windows.task_end("Statspad"), "/end"),
    "run": ("Ready", lambda: windows.task_run("Statspad"), "/run"),
}


class WindowsOperations(unittest.TestCase):
    def sched(self, state, stuck=False, **faults):
        s = Scheduler(state, stuck, **faults)
        for p in s.patches():
            self.enterContext(p)
        return s

    def test_each_fault_in_each_operation_is_failed_and_changes_nothing(self):
        for op, (before, call, command) in WIN_OPS.items():
            for fault, value in FAULTS.items():
                with self.subTest(op=op, fault=fault):
                    s = self.sched(before, **{command: value})
                    r = call()
                    self.assertTrue(r.is_failed, (op, fault, r))
                    self.assertTrue(r.reason)
                    self.assertEqual(s.state, before, "the task is as it was: nothing deleted, created or ended")

    def test_a_failed_query_before_delete_or_end_means_no_delete_or_end(self):
        for op in ("delete", "end"):
            before, call, command = WIN_OPS[op]
            for fault, value in FAULTS.items():
                with self.subTest(op=op, fault=fault):
                    s = self.sched(before, query=value)
                    self.assertTrue(call().is_failed)
                    self.assertNotIn(command, s.calls)
                    self.assertEqual(s.state, before)

    def test_absent_only_on_task_schedulers_own_not_found(self):
        self.sched(None)
        self.assertTrue(windows.task_query("Statspad").is_absent)
        self.assertTrue(windows.task_delete("Statspad").is_absent)
        self.assertTrue(windows.task_end("Statspad").is_absent)
        for fault, value in FAULTS.items():
            with self.subTest(fault=fault):
                self.sched(None, query=value)
                self.assertTrue(windows.task_query("Statspad").is_failed)

    def test_the_happy_paths(self):
        s = self.sched(None)
        self.assertTrue(windows.task_create("Statspad", TASK_XML).is_ok)
        self.assertTrue(windows.task_run("Statspad").is_ok)
        self.assertEqual(s.state, "Running")
        self.assertTrue(windows.task_end("Statspad").is_ok)
        self.assertTrue(windows.task_delete("Statspad").is_ok)
        self.assertIsNone(s.state)

    def test_an_older_task_never_confirms_a_failed_replacement(self):
        # an existing Ready task, and a /Create that exits 0 with "Access is denied" on stderr
        # leaving the old definition: create was confirmed because a task of that name existed
        for answer in ((0, "", "ERROR: Access is denied."), (0, "REGISTERED\n", "")):
            with self.subTest(answer=answer):
                s = self.sched("Ready", register=answer)            # answers, changes nothing
                r = windows.task_create("Statspad", TASK_XML)
                self.assertTrue(r.is_failed, r)
                self.assertEqual(s.definition, OLD_DEF)
        s = self.sched("Ready")                                      # a real replacement: ok, and it is ours
        self.assertTrue(windows.task_create("Statspad", TASK_XML).is_ok)
        self.assertEqual(s.definition["args"], "-m statspad supervise --data D:\\d")

    def test_malformed_rows_are_failed_not_a_crash(self):
        for case, change in MALFORMED_ROWS.items():
            with self.subTest(case=case):
                self.sched("Ready", query=_answer(**change))
                self.assertTrue(windows.task_query("Statspad").is_failed)
                self.assertTrue(windows.task_create("Statspad", TASK_XML).is_failed)
                self.assertTrue(windows.task_delete("Statspad").is_failed)
        self.sched("Ready", query=_answer())                        # the well-formed answer still reads
        self.assertTrue(windows.task_query("Statspad").is_ok)

    def test_a_disabled_task_never_confirms_autostart_on(self):
        # a matching read-back marked Disabled was accepted as "on" (setup 200)
        s = self.sched("Disabled")                       # registering over it leaves it disabled
        r = windows.task_create("Statspad", TASK_XML)
        self.assertTrue(r.is_failed, r)
        self.assertIn("disabled", r.reason)
        self.assertEqual(s.definition["args"], "-m statspad supervise --data D:\\d")   # ours, but it won't run

    def test_every_part_of_the_definition_is_checked(self):
        want = windows._wanted(TASK_XML)
        good = Scheduler("Ready")
        good.definition = dict(want)
        info = good.info()
        self.assertIsNone(windows.definition_problem(info, want))
        self.assertIsNone(windows.definition_problem(dict(info, Triggers=[dict(info["Triggers"][0], UserId="user")]),
                                                     want))                 # the same account without the domain
        bad = [("Execute", "C:\\other.exe"), ("Arguments", "-m statspad run"), ("WorkingDirectory", "C:\\x")]
        for k, v in bad:
            self.assertIsNotNone(windows.definition_problem(dict(info, Actions=[dict(info["Actions"][0], **{k: v})]),
                                                            want), k)
        for k, v in (("Delay", "PT0S"), ("UserId", "PC\\someone"), ("Enabled", False), ("Kind", "MSFT_TaskBootTrigger"),
                     ("UserId", None)):
            self.assertIsNotNone(windows.definition_problem(dict(info, Triggers=[dict(info["Triggers"][0], **{k: v})]),
                                                            want), k)
        self.assertIsNotNone(windows.definition_problem(dict(info, Actions=info["Actions"] * 2), want))
        self.assertIsNotNone(windows.definition_problem(dict(info, Triggers=[]), want))

    def test_only_ready_or_disabled_counts_as_stopped(self):
        # state Unknown passed as "not running", and no end was even tried
        for state in ("Unknown", "Queued", "Running"):
            with self.subTest(state=state):
                s = self.sched(state, stuck=True)               # /End says SUCCESS, the state never moves
                r = windows.task_end("Statspad")
                self.assertTrue(r.is_failed, r)
                self.assertIn("/end", s.calls)
                self.assertGreaterEqual(s.clock[0], windows.END_WAIT)   # polled up to the deadline, no further
                self.assertLess(s.clock[0], windows.END_WAIT + 1)
                s = self.sched(state)                           # it does end: Ready shows, ok
                self.assertTrue(windows.task_end("Statspad").is_ok)
        for state in ("Ready", "Disabled"):
            s = self.sched(state)
            self.assertTrue(windows.task_end("Statspad").is_ok)
            self.assertNotIn("/end", s.calls)

    @WINDOWS_ONLY
    def test_a_live_listener_is_found_on_ipv4_and_ipv6(self):
        # netstat -p TCP missed an IPv6 listener and called the port free. Real sockets here.
        for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            with self.subTest(family=family.name):
                try:
                    s = socket.socket(family, socket.SOCK_STREAM)
                    s.bind((host, 0))
                except OSError:
                    self.skipTest("no %s on this PC" % family.name)
                with s:
                    s.listen(1)
                    self.assertEqual(windows.listener(s.getsockname()[1]), os.getpid())

    def test_the_port_list_fails_loudly(self):
        conn = types.SimpleNamespace(status=psutil.CONN_LISTEN, laddr=types.SimpleNamespace(ip="::", port=8790),
                                     pid=None)
        with mock.patch.object(windows.psutil, "net_connections", return_value=[conn]):
            self.assertRaises(OSError, windows.listener, 8790)       # held, owner unknown: not "free"
        with mock.patch.object(windows.psutil, "net_connections", side_effect=psutil.AccessDenied()):
            self.assertRaises(OSError, windows.listener, 8790)

    def test_an_op_is_never_a_truth_value(self):
        self.assertRaises(TypeError, bool, platform.failed("x"))
        self.assertRaises(TypeError, bool, platform.absent())
        self.assertRaises(TypeError, bool, platform.ok())


class WindowsEntryPoints(unittest.TestCase):
    """The CLI on Windows, with the real Windows adapter around the stand-in scheduler."""

    def setUp(self):
        self.out = io.StringIO()
        self.pf = Path(tempfile.mkdtemp()) / "statspad.pid"
        for p in (mock.patch.object(cli, "os_adapter", lambda: windows),
                  mock.patch.object(cli, "launch_agent", lambda: None),
                  mock.patch.object(cli, "pidfile", return_value=self.pf),
                  mock.patch.object(cli.time, "sleep"),
                  mock.patch.object(cli.paths, "data_dir", return_value=self.pf.parent),
                  mock.patch.object(windows, "current_user", lambda: "PC\\user"),
                  mock.patch.object(windows.psutil, "net_connections", return_value=[]),    # nothing listens
                  contextlib.redirect_stdout(self.out)):
            self.enterContext(p)

    def sched(self, state, stuck=False, **faults):
        s = Scheduler(state, stuck, **faults)
        for p in s.patches():
            self.enterContext(p)
        return s

    def run_cli(self, *argv):
        self.out.seek(0)
        self.out.truncate()
        return cli.main(list(argv))

    def test_autostart_off_with_a_failed_query_or_delete(self):
        # a denied query was "already off", exit 0, and the task was never deleted
        for command in ("query", "/delete"):
            for fault, value in FAULTS.items():
                with self.subTest(command=command, fault=fault):
                    s = self.sched("Ready", **{command: value})
                    self.assertEqual(self.run_cli("autostart", "off"), 1)
                    self.assertEqual(s.state, "Ready")
                    text = self.out.getvalue()
                    self.assertIn("Autostart may still be on", text)
                    self.assertNotIn("already off", text)
                    self.assertNotIn("Autostart off.", text)

    def test_autostart_on_with_a_failed_create(self):
        for command in ("register", "query"):
            for fault, value in FAULTS.items():
                with self.subTest(command=command, fault=fault):
                    self.sched(None, **{command: value})
                    self.assertEqual(self.run_cli("autostart", "on"), 1)
                    self.assertIn("Couldn't confirm that autostart is on", self.out.getvalue())

    def test_stop_with_a_refused_task_end(self):
        # task present, no PID file, no listener, /End denied: was exit 0 and "It wasn't running"
        for command in ("/end", "query"):
            for fault, value in FAULTS.items():
                with self.subTest(command=command, fault=fault):
                    s = self.sched("Running", **{command: value})
                    self.assertEqual(self.run_cli("stop"), 1)
                    self.assertEqual(s.state, "Running")
                    text = self.out.getvalue()
                    self.assertIn("Could not end the autostart task", text)
                    self.assertNotIn("wasn't running", text)
                    self.assertNotIn("Stopped", text)

    def test_autostart_on_over_an_older_task_that_wasnt_replaced(self):
        # through the CLI: was exit 0
        for answer in ((0, "", "ERROR: Access is denied."), (0, "REGISTERED\n", "")):
            with self.subTest(answer=answer):
                s = self.sched("Ready", register=answer)
                self.assertEqual(self.run_cli("autostart", "on"), 1)
                self.assertEqual(s.definition, OLD_DEF)
                self.assertNotIn("Autostart on", self.out.getvalue())

    def test_autostart_on_over_a_disabled_task(self):
        self.sched("Disabled")
        self.assertEqual(self.run_cli("autostart", "on"), 1)
        self.assertIn("disabled", self.out.getvalue())
        self.assertNotIn("Autostart on", self.out.getvalue())

    def test_stop_with_a_task_in_an_unknown_state(self):
        # through the CLI: no PID file, no listener, task Unknown: was exit 0
        s = self.sched("Unknown", stuck=True)
        self.assertEqual(self.run_cli("stop"), 1)
        self.assertIn("/end", s.calls)
        self.assertIn("still Unknown", self.out.getvalue())
        self.assertNotIn("wasn't running", self.out.getvalue())

    def test_stop_with_an_unreadable_port_list(self):
        self.pf.write_text(json.dumps({"port": 8790}))
        self.sched(None)
        with mock.patch.object(windows.psutil, "net_connections", side_effect=psutil.AccessDenied()):
            self.assertEqual(self.run_cli("stop"), 1)
        self.assertNotIn("wasn't running", self.out.getvalue())
        self.assertTrue(self.pf.exists(), "the PID file is kept")

    def test_start_with_a_failed_query_launches_nothing(self):
        for fault, value in FAULTS.items():
            with self.subTest(fault=fault):
                s = self.sched("Ready", query=value)
                with mock.patch.object(windows, "spawn_detached", side_effect=AssertionError("launched")):
                    self.assertEqual(self.run_cli("start"), 1)
                self.assertNotIn("/run", s.calls)

    def test_status_says_unknown(self):
        self.sched("Ready", query=FAULTS["denied"])
        with mock.patch.object(windows, "listener", lambda port: None), \
                mock.patch.object(cli, "lan_ip", lambda: "192.168.1.2"):
            self.assertEqual(self.run_cli("status"), 0)
        self.assertIn("Autostart:  unknown", self.out.getvalue())

    def test_the_happy_paths(self):
        s = self.sched(None)
        self.assertEqual(self.run_cli("autostart", "off"), 0)
        self.assertIn("already off", self.out.getvalue())
        self.assertEqual(self.run_cli("autostart", "on"), 0)
        self.assertEqual(s.state, "Ready")
        s.state = "Running"
        self.assertEqual(self.run_cli("stop"), 0)
        self.assertEqual(s.state, "Ready")
        self.assertEqual(self.run_cli("autostart", "off"), 0)
        self.assertIsNone(s.state)


# operation -> (loaded before, plist there before, on, the launchctl verb faulted)
MAC_OPS = {
    "print (off)": (True, True, False, "print"),
    "unload": (True, True, False, "unload"),
    "load": (False, False, True, "load"),
    "print (after load)": (False, False, True, "print"),
}
# exit-0 `launchctl list` tables the old parser read as "not loaded"
MALFORMED_LISTS = ("PID\tStatus\tLabel\tExtra\n-\t0\tcom.apple.Finder\n",
                   "PID\tStatus\tLabel\nabc\txyz\tcom.apple.Finder\n")


class MacOperations(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.dict(os.environ, {"STATSPAD_DATA": str(self.home / "data")})
        p.start()
        self.addCleanup(p.stop)

    def agent(self, loaded, plist, **faults):
        d = Launchd(loaded=loaded, **faults)
        la = macos.LaunchAgent(home=self.home, run=d.run, python="/py", uid=501)
        la.path.unlink(missing_ok=True)
        if plist:
            la.dir.mkdir(parents=True, exist_ok=True)
            la.path.write_bytes(b"<plist/>")
        return d, la

    def test_each_fault_in_each_operation_is_failed_and_deletes_nothing_unverified(self):
        for op, (loaded, plist, on, verb) in MAC_OPS.items():
            for fault, value in FAULTS.items():
                if verb == "print" and fault == "garbage":
                    continue                       # exit 0 from print is "loaded" by contract; its text is not read
                with self.subTest(op=op, fault=fault):
                    d, la = self.agent(loaded, plist, **{verb: value})
                    r = la.set(on)
                    self.assertTrue(r.is_failed, (op, fault, r))
                    self.assertTrue(r.reason)
                    if not on:
                        self.assertTrue(la.path.exists(), "the plist stays: the job may still be loaded")
                        self.assertTrue(d.loaded)
                    elif verb == "print":
                        self.assertTrue(la.path.exists(), "launchd's state unknown: the plist stays")

    def test_a_failed_print_means_no_unload(self):
        for fault, value in FAULTS.items():
            if fault == "garbage":
                continue
            with self.subTest(fault=fault):
                d, la = self.agent(True, True, print=value)
                self.assertTrue(la.set(False).is_failed)
                self.assertNotIn("unload", d.verbs())

    def test_a_malformed_launchd_list_never_deletes_the_plist(self):
        # a loaded job and an exit-0 `launchctl list` the old parser read as "not loaded": the
        # plist was deleted with no unload and the job stayed loaded. `list` isn't read any more.
        for table in MALFORMED_LISTS:
            with self.subTest(table=table):
                d, la = self.agent(True, True, list=(0, table, ""))
                self.assertTrue(la.set(False).is_ok)
                self.assertNotIn("list", d.verbs())
                self.assertEqual(d.verbs(), ["print", "unload", "print"])
                self.assertFalse(d.loaded)                 # gone only because the job really was unloaded first

    def test_the_plist_is_deleted_only_after_launchds_not_found(self):
        # exit 0: loaded, whatever it printed; 113: absent; any other exit, or none: failed, the plist stays
        for answer, loaded in (((0, "", ""), True), ((0, "\x00junk", "Could not find service"), True),
                               ((113, "", ""), False)):
            with self.subTest(answer=answer):
                d, la = self.agent(False, True, print=answer)
                r = la.loaded()
                self.assertEqual((r.is_ok, r.is_absent), (loaded, not loaded))
        for answer in ((1, "", "Bad request."), (3, "", ""), (112, "", ""), (5, "", "Could not find service"),
                       subprocess.TimeoutExpired(["launchctl"], 10), OSError("no launchctl")):
            with self.subTest(answer=answer):
                d, la = self.agent(False, True, print=answer)
                self.assertTrue(la.loaded().is_failed)
                r = la.set(False)
                self.assertTrue(r.is_failed)
                self.assertTrue(la.path.exists())
                self.assertNotIn("unload", d.verbs())
        # a job still loaded after an unload that said OK (print keeps answering 0): failed, the plist stays
        d, la = self.agent(True, True, unload=(0, "", ""))
        r = la.set(False)
        self.assertTrue(r.is_failed)
        self.assertTrue(la.path.exists())
        self.assertIn("still loaded", r.reason)

    def test_without_a_user_id_nothing_is_certified(self):
        d, la = self.agent(False, True)
        la.uid = None
        self.assertTrue(la.loaded().is_failed)
        self.assertTrue(la.set(False).is_failed)
        self.assertTrue(la.path.exists())
        self.assertEqual(d.calls, [])

    def test_a_load_that_timed_out_but_loaded_keeps_the_plist(self):
        d, la = self.agent(False, False)

        def slow_load(cmd, **kw):
            if cmd[1] == "load":
                d.loaded = True                            # launchd did load it, launchctl never said so
                raise subprocess.TimeoutExpired(cmd, 10)
            return Launchd.run(d, cmd, **kw)
        la.run = slow_load
        r = la.set(True)
        self.assertTrue(r.is_failed)
        self.assertTrue(la.path.exists(), "loaded: the plist is what `autostart off` needs")
        self.assertIn("it is loaded", r.reason)

    def test_an_unreadable_plist_folder_is_failed_not_off(self):
        d, la = self.agent(True, True)
        with mock.patch.object(Path, "stat", side_effect=PermissionError("denied")):
            self.assertTrue(la.get().is_failed)
            self.assertTrue(la.set(False).is_failed)
        self.assertEqual(d.calls, [])

    def test_absent_only_on_launchds_not_found(self):
        d, la = self.agent(False, True)
        self.assertTrue(la.loaded().is_absent)
        d.loaded = True
        self.assertTrue(la.loaded().is_ok)

    def test_the_cli_exits_1_and_keeps_the_plist(self):
        for verb in ("print", "unload"):
            for fault, value in FAULTS.items():
                with self.subTest(verb=verb, fault=fault):
                    d, la = self.agent(True, True, **{verb: value})
                    out = io.StringIO()
                    with on_mac(), mock.patch.object(macos, "autostart", lambda: la), contextlib.redirect_stdout(out):
                        self.assertEqual(cli.main(["autostart", "off"]), 1)
                    self.assertIn("Autostart may still be on", out.getvalue())
                    self.assertTrue(la.path.exists())


class SetupApi(Base):
    """The setup API answers 502 with the reason, and shows an unreadable state as unknown, never as off."""

    async def test_windows_failures_are_502_with_the_reason(self):
        cases = [("Ready", False, "query"), ("Ready", False, "/delete"), (None, True, "register"), (None, True, "query"),
                 ("Ready", True, "register")]                       # an older task stays
        with mock.patch.object(cli, "os_adapter", lambda: windows), mock.patch.object(cli, "launch_agent", lambda: None), \
                mock.patch.object(windows, "current_user", lambda: "PC\\user"), \
                mock.patch.object(cli.paths, "data_dir", return_value=self.data):
            self.app["onboard"].autostart = cli.TaskAutostart()
            for before, on, command in cases:
                for fault, value in FAULTS.items():
                    with self.subTest(before=before, on=on, command=command, fault=fault):
                        s = Scheduler(before, **{command: value})
                        with mock.patch.object(windows, "RUN", s):
                            r = await self.save({"autostart": on}, status=502)
                        self.assertEqual(r["error"], "autostart_failed")
                        self.assertIn("Couldn't confirm the autostart change", r["message"])
                        if not (on and command == "query"):     # a create it couldn't confirm: failed, task may exist
                            self.assertEqual(s.state, before)
            for case, change in MALFORMED_ROWS.items():          # a null action was HTTP 500
                with self.subTest(case=case):
                    with mock.patch.object(windows, "RUN", Scheduler(None, query=_answer(**change))):
                        r = await self.save({"autostart": True}, status=502)
                    self.assertEqual(r["error"], "autostart_failed")
            with self.subTest(case="disabled task"):            # was 200
                with mock.patch.object(windows, "RUN", Scheduler("Disabled")):
                    r = await self.save({"autostart": True}, status=502)
                self.assertEqual(r["error"], "autostart_failed")
                self.assertIn("disabled", r["message"])
            s = Scheduler("Ready", query=FAULTS["denied"])
            with mock.patch.object(windows, "RUN", s):
                st = await self.state()
            self.assertIsNone(st["autostart"])
            self.assertIn("Access is denied", st["autostart_error"])
            with mock.patch.object(windows, "RUN", Scheduler("Ready")):
                st = await self.state()
            self.assertEqual((st["autostart"], st["autostart_error"]), (True, None))

    async def test_mac_failures_are_502_with_the_reason(self):
        home = Path(tempfile.mkdtemp())
        for verb in ("print", "unload"):
            for fault, value in FAULTS.items():
                with self.subTest(verb=verb, fault=fault):
                    d = Launchd(loaded=True, **{verb: value})
                    la = macos.LaunchAgent(home=home, run=d.run, python="/py", uid=501)
                    la.dir.mkdir(parents=True, exist_ok=True)
                    la.path.write_bytes(b"<plist/>")
                    self.app["onboard"].autostart = la
                    r = await self.save({"autostart": False}, status=502)
                    self.assertEqual(r["error"], "autostart_failed")
                    self.assertTrue(la.path.exists())


if __name__ == "__main__":
    unittest.main()
