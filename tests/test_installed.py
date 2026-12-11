# SPDX-License-Identifier: AGPL-3.0-or-later
"""The installed app (PyInstaller, packaging/): which program runs a command when there is no Python, how the
background processes are recognised, and the commands the installer uses: `statspad open` (Start menu, last page)
and `statspad purge --yes` (uninstall, "delete my data"). Nothing here starts a process, registers a task or
touches the real keychain."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from statspad import cli, onboard, pairing, paths, platform
from statspad.platform import windows
from tests.helpers import WINDOWS_ONLY

APP = Path("C:/Users/me/AppData/Local/Programs/Statspad") if os.name == "nt" else Path("/Applications/Statspad.app/Contents/MacOS")


class Frozen(unittest.TestCase):
    def frozen(self, exe_name="statspad.exe"):
        """sys.frozen and sys.executable as PyInstaller sets them in the installed app."""
        p1 = mock.patch.object(sys, "frozen", True, create=True)
        p2 = mock.patch.object(sys, "executable", str(APP / exe_name))
        for p in (p1, p2):
            p.start()
            self.addCleanup(p.stop)

    def test_from_source_it_is_python_dash_m(self):
        self.assertFalse(paths.frozen())
        self.assertEqual(paths.launcher()[1:], ["-m", "statspad"])
        self.assertEqual(cli.task_args()[:3], ["-m", "statspad", "supervise"])

    @unittest.skipUnless(os.name == "nt", "Windows program names")
    def test_installed_runs_its_own_program(self):
        self.frozen()
        self.assertTrue(paths.frozen())
        self.assertEqual(paths.launcher(), [str(APP / "statspad.exe")])
        self.assertEqual(windows.statspad_cmd(), [str(APP / "statspad.exe")])
        self.assertEqual(windows.statspad_cmd(True), [str(APP / "statspad.exe")])
        self.assertEqual(cli.task_args()[0], "supervise")                              # no -m statspad
        with mock.patch.object(windows, "current_user", return_value="PC\\me"):
            xml = windows.task_xml(8790, "D:\\data", cli.task_args())
        self.assertIn("<Command>%s</Command>" % (APP / "statspad.exe"), xml)
        self.assertIn("<Arguments>supervise --data ", xml)

    @WINDOWS_ONLY
    def test_installed_programs_count_as_statspad(self):
        for line, cmd in [('"C:\\P\\Statspad\\server\\statspad.exe" supervise --data "C:\\d"', "supervise"),
                          ("statspad.exe run", "run"), ("statspad.exe --port 8791 run", "run"),
                          ("/Applications/Statspad.app/Contents/Resources/server/statspad run", "run")]:
            self.assertTrue(cli.runs_statspad(cli.split_cmdline(line), cmd), line)
        for line, cmd in [("statspad.exe run", "supervise"), ("statspad.exe", "run"),
                          ("statspad-evil.exe run", "run"), ("notstatspad.exe run", "run")]:
            self.assertFalse(cli.runs_statspad(cli.split_cmdline(line), cmd), line)

    @unittest.skipUnless(os.name == "nt", "Windows paths")
    def test_only_this_installs_programs_are_ours(self):
        self.assertFalse(cli.our_program(str(APP / "statspad.exe")))         # from source: only a Python is ours
        self.assertTrue(cli.our_program("C:\\Py\\python.exe"))
        self.frozen()
        self.assertTrue(cli.our_program(str(APP / "statspad.exe")))
        self.assertTrue(cli.our_program(str(APP / "STATSPAD.EXE")))
        self.assertFalse(cli.our_program("C:\\Users\\me\\Downloads\\statspad.exe"))    # same name, another folder
        self.assertFalse(cli.our_program(str(APP / "other.exe")))

    @unittest.skipUnless(os.name == "nt", "Windows adapter")
    def test_ours_needs_the_creation_time_and_the_command(self):
        self.frozen()
        exe = str(APP / "statspad.exe")
        osa = mock.Mock()
        osa.identity.return_value = {"created": 5, "exe": exe, "cmdline": '"%s" supervise' % exe}
        self.assertTrue(cli.ours(osa, {"pid": 9, "created": 5}, "supervisor"))
        self.assertFalse(cli.ours(osa, {"pid": 9, "created": 6}, "supervisor"))         # PID reused
        self.assertFalse(cli.ours(osa, {"pid": 9, "created": 5}, "server"))             # not `run`

    @unittest.skipIf(os.name == "nt", "macOS and Linux: one program")
    def test_launch_agent_runs_the_app_program_when_installed(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", "/Applications/Statspad.app/Contents/MacOS/statspad"):
            self.assertEqual(paths.launcher(), ["/Applications/Statspad.app/Contents/MacOS/statspad"])
            self.assertEqual(["run" if a == "supervise" else a for a in cli.task_args()][0], "run")


class OpenCommand(unittest.TestCase):
    """`statspad open`: start when needed, never a second copy, then the setup page through a one-time link."""
    def setUp(self):
        self.out = []
        p = mock.patch("builtins.print", side_effect=lambda *a: self.out.append(" ".join(map(str, a))))
        p.start()
        self.addCleanup(p.stop)

    def run_open(self, running, start_code=0, link_code=0):
        calls = {}
        with mock.patch.object(cli, "status", return_value=(1, 2) if running else (None, None)), \
                mock.patch.object(cli, "answers", return_value=running), \
                mock.patch.object(cli, "start", return_value=start_code) as start, \
                mock.patch.object(cli, "setup_link", return_value=link_code) as link:
            code = cli.open_cmd()
        calls["start"], calls["link"] = start.call_count, link.call_args
        return code, calls

    def test_already_running_opens_the_page_and_says_so(self):
        code, calls = self.run_open(running=True)
        self.assertEqual((code, calls["start"]), (0, 0))                   # no second copy
        self.assertEqual(calls["link"], mock.call(clicked=True, note="running", page="app"))
        self.assertIn("Statspad is already running.", self.out)

    def test_not_running_starts_then_opens(self):
        code, calls = self.run_open(running=False)
        self.assertEqual((code, calls["start"]), (0, 1))
        self.assertEqual(calls["link"], mock.call(clicked=True, note=None, page="app"))   # the app page, not setup

    def test_a_failed_start_opens_nothing_and_says_where_the_log_is(self):
        code, calls = self.run_open(running=False, start_code=1)
        self.assertEqual(code, 1)
        self.assertIsNone(calls["link"])
        self.assertIn("couldn't start", "\n".join(self.out))

    def test_without_a_console_the_message_is_a_box(self):
        shown = []
        osa = mock.Mock(message=lambda t, m: shown.append(m))
        with mock.patch.object(sys, "stdout", None), mock.patch.object(cli, "os_adapter", return_value=osa):
            cli.tell("Statspad couldn't start.")
        self.assertEqual(shown, ["Statspad couldn't start."])

    def test_clicked_opens_the_browser_but_never_in_ci_or_with_no_browser(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("STATSPAD_NO_BROWSER", None)
            os.environ.pop("CI", None)
            self.assertTrue(onboard.may_open_browser(clicked=True))
            os.environ["CI"] = "1"
            self.assertFalse(onboard.may_open_browser(clicked=True))
        with mock.patch.dict(os.environ, {"STATSPAD_NO_BROWSER": "1"}):
            self.assertFalse(onboard.may_open_browser(clicked=True))


class FakeKeyring:
    def __init__(self, stuck=()):
        self.store, self.stuck = {}, set(stuck)

    def get_password(self, service, user):
        return self.store.get((service, user))

    def set_password(self, service, user, value):
        self.store[(service, user)] = value

    def delete_password(self, service, user):
        if user.split("@")[0] in self.stuck:
            return                                       # says nothing, deletes nothing
        self.store.pop((service, user), None)


class Purge(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        self.data = self.base / "Statspad"
        (self.data / "logs").mkdir(parents=True)
        (self.data / "pairing.json").write_text("{}")
        self.kr = FakeKeyring()
        self.out = []
        for p in (mock.patch.dict(os.environ, {"STATSPAD_DATA": str(self.data)}),
                  mock.patch("builtins.print", side_effect=lambda *a: self.out.append(" ".join(map(str, a)))),
                  mock.patch.object(cli, "stop", return_value=0),
                  mock.patch.object(cli, "autostart_obj", return_value=mock.Mock(**{"set.return_value": platform.absent()})),
                  mock.patch.object(pairing.Secrets, "__init__", self.secrets_init())):
            p.start()
            self.addCleanup(p.stop)

    def secrets_init(self):
        kr = self.kr

        def init(s, data_dir, use_keyring=True):
            s.dir, s.file, s.account, s.cache = Path(data_dir), Path(data_dir) / ".secrets.json", "acc", {}
            s.keyring, s.where = kr, "keychain"
        return init

    def put(self, *names, account="acc"):
        for n in names:
            self.kr.set_password(pairing.KEYRING_SERVICE, "%s@%s" % (n, account), "x")

    def test_needs_yes(self):
        self.assertEqual(cli.main(["purge"]), 2)
        self.assertTrue(self.data.exists())

    def test_deletes_keychain_entries_and_the_folder(self):
        self.put(*pairing.ALL_SECRETS)
        self.put("pepper", account="other")              # another data folder's entry stays
        self.assertEqual(cli.main(["purge", "--yes"]), 0)
        self.assertFalse(self.data.exists())
        self.assertEqual(list(self.kr.store), [(pairing.KEYRING_SERVICE, "pepper@other")])
        self.assertIn("Deleted 6 keychain entries and the data folder", "\n".join(self.out))

    def test_every_secret_name_is_known(self):
        self.assertEqual(set(pairing.ALL_SECRETS),
                         {"pepper", "admin", "mcp", "calendar_url", "key_openai", "key_anthropic"})

    def test_a_stuck_entry_is_a_failure(self):
        self.kr.stuck = {"admin"}
        self.put("pepper", "admin")
        self.assertEqual(cli.main(["purge", "--yes"]), 1)
        self.assertIn("admin: still in the keychain", "\n".join(self.out))

    def test_refuses_a_folder_not_named_statspad(self):
        other = self.base / "Documents"
        other.mkdir()
        with mock.patch.dict(os.environ, {"STATSPAD_DATA": str(other)}):
            self.assertEqual(cli.main(["purge", "--yes"]), 1)
        self.assertTrue(other.exists())
        self.assertIn("Refused", "\n".join(self.out))

    def test_still_running_is_reported(self):
        with mock.patch.object(cli, "stop", return_value=1):
            self.assertEqual(cli.main(["purge", "--yes"]), 1)
        self.assertIn("may still be running", "\n".join(self.out))

    def test_no_data_folder_is_fine(self):
        shutil.rmtree(self.data)
        self.assertEqual(cli.main(["purge", "--yes"]), 0)


class SetupLinkNote(unittest.IsolatedAsyncioTestCase):
    async def test_running_note_lands_on_setup_with_the_note(self):
        from aiohttp.test_utils import make_mocked_request
        ob = mock.Mock()
        ob.use_link.return_value = True
        ob.open_session.return_value = "TOK"
        app = {"onboard": ob}
        for q, want in (("t=abc&n=running", "/setup#s=TOK&go=running"), ("t=abc&n=pair", "/setup#s=TOK&go=pair"),
                        ("t=abc", "/setup#s=TOK"), ("t=abc&n=evil", "/setup#s=TOK"),
                        ("t=abc&n=pair%23x", "/setup#s=TOK")):
            req = make_mocked_request("GET", "/setup/open?" + q, app=app, headers={"Host": "127.0.0.1:8790"})
            with mock.patch.object(onboard.access, "is_loopback", return_value=True):
                resp = await onboard.setup_open(req)
            self.assertEqual(resp.headers["Location"], want)


if __name__ == "__main__":
    unittest.main()
