# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runs tools/test_connect.js: the page's pure connection logic (#k= handoff, ring order, address memory)."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class ConnectCore(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_connect_core(self):
        r = subprocess.run(["node", str(ROOT / "tools" / "test_connect.js")], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("connect-core OK", r.stdout)


if __name__ == "__main__":
    unittest.main()
