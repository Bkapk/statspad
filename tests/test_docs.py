# SPDX-License-Identifier: AGPL-3.0-or-later
"""Docs that must match the code: what each system's commands are, and how each pairing path is
approved. Run: .venv\\Scripts\\python -m unittest -v tests.test_docs"""
import re
import unittest
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs"


def read(name):
    return (DOCS / name).read_text(encoding="utf-8")


class Versions(unittest.TestCase):
    def test_readme_and_features_name_no_other_version(self):
        """A release number written into the README or features.md goes stale at the next release."""
        import statspad
        ok = statspad.__version__.split(".dev")[0]
        for path in (DOCS.parent / "README.md", DOCS / "features.md"):
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                for v in re.findall(r"(?<![\w.])v?(\d+\.\d+\.\d+)(?![\w.]*\d)", line):
                    self.assertEqual(v, ok, "%s:%d names version %s, not %s" % (path.name, n, v, ok))


class Install(unittest.TestCase):
    def test_stop_and_start_are_given_to_windows_readers_only(self):
        """`statspad start` and `stop` exist only on Windows (cli.start/stop go through platform.current(), which
        refuses elsewhere). In install.md they may only appear under a Windows heading or label."""
        label = None
        for n, line in enumerate(read("install.md").splitlines(), 1):
            m = re.match(r"^(?:#+ |- )?\*{0,2}(Windows|macOS and Linux|macOS|Linux)\b", line)
            if m:
                label = m.group(1)
            elif re.match(r"^#+ ", line):
                label = None
            for cmd in re.findall(r"statspad (start|stop)\b", line):
                ok = label == "Windows" or "isn't available" in line
                self.assertTrue(ok, "install.md:%d gives `statspad %s` outside Windows: %s" % (n, cmd, line))

    def test_each_system_has_its_own_update_and_uninstall(self):
        text = read("install.md")
        for part in ("## Update", "## Uninstall"):
            sec = text.split(part, 1)[1].split("\n## ", 1)[0]
            for system in ("Windows", "macOS", "Linux"):
                self.assertIn(system, sec, "%s says nothing for %s" % (part, system))
        self.assertIn(".venv/bin/python -m pip install -e .", text)          # the Mac's own pip path


class Pairing(unittest.TestCase):
    def test_the_setup_code_path_is_described_as_its_own_approval(self):
        """onboard.api_unlock pairs the owner's screen straight away (tests/test_setup.py
        test_one_time_code_pairs_the_tablet_as_owner); only `pair` and setup's Pair step ask the PC."""
        text = read("pairing.md")
        self.assertNotIn("all of them end with your approval", text)
        self.assertIn("The setup code is itself the approval", text)
        self.assertIn("Then the screen and the PC both show a 4-digit **check number**", text)

    def test_the_link_lifetime_names_the_grace_period(self):
        """A killed pairing view leaves the link working for LINK_IDLE seconds; the docs say so."""
        from statspad import pairing
        for name in ("pairing.md", "manual.md", "security.md"):
            self.assertIn("%d seconds" % pairing.LINK_IDLE, read(name), name)


class Security(unittest.TestCase):
    def test_the_host_check_is_described_as_it_works(self):
        """access.host_ok takes any IP literal (rebinding needs a DNS name), not only this PC's IPs."""
        from statspad import access
        app = {"host_names": {"localhost", "statspad-pc.local"}}
        for host in ("10.1.2.3:8790", "192.168.1.99", "[::1]:8790", "localhost:8790", "statspad-pc.local"):
            self.assertTrue(access.host_ok(app, host), host)
        self.assertFalse(access.host_ok(app, "evil.example:8790"))
        text = read("security.md")
        self.assertNotIn("(its IP,", text)
        self.assertIn("isn't an IP address, `localhost`, this PC's name", text)

    def test_the_assistants_folder_is_not_called_empty(self):
        """The CLI assistants run in .assistant/, which keeps claude-system.md and codex-instructions.md
        (statspad/assistant.py)."""
        src = (DOCS.parent / "statspad" / "assistant.py").read_text(encoding="utf-8")
        for f in ("claude-system.md", "codex-instructions.md"):
            self.assertIn(f, src)
        for name in ("security.md", "architecture.md", "manual.md"):
            self.assertNotIn("empty folder", read(name), name)
        self.assertIn("claude-system.md", read("security.md"))

    def test_the_demo_is_described(self):
        self.assertIn("**The demo** (`statspad demo`) listens on `127.0.0.1` only", read("security.md"))


if __name__ == "__main__":
    unittest.main()
