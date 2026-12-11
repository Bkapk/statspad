# SPDX-License-Identifier: AGPL-3.0-or-later
"""CI hardening: every action pinned to a full commit SHA with its version, Dependabot keeping the
pins fresh, no checkout leaving the token in .git/config, and pyflakes at the version in uv.lock.
Run: .venv\\Scripts\\python -m unittest -v tests.test_ci"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


class Workflows(unittest.TestCase):
    def test_every_action_is_pinned_to_a_commit_with_its_version(self):
        n = 0
        for f in WORKFLOWS:
            for line in f.read_text(encoding="utf-8").splitlines():
                m = re.match(r"^\s*-?\s*uses:\s*(\S+)(.*)$", line)
                if not m or m.group(1).startswith("./"):
                    continue
                n += 1
                self.assertRegex(m.group(1), r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$", "%s: %s" % (f.name, line))
                self.assertRegex(m.group(2), r"#\s*v\d+\.\d+\.\d+\s*$", "%s: no version comment: %s" % (f.name, line))
        self.assertGreater(n, 0)

    def test_dependabot_updates_the_actions(self):
        text = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
        self.assertIn("package-ecosystem: github-actions", text)

    def test_no_checkout_keeps_the_token(self):
        for f in WORKFLOWS:
            lines = f.read_text(encoding="utf-8").splitlines()
            for i, line in enumerate(lines):
                if re.search(r"uses:\s*actions/checkout@", line):
                    block = []
                    for nxt in lines[i + 1:]:
                        if re.match(r"^\s*- ", nxt):
                            break
                        block.append(nxt)
                    self.assertIn("persist-credentials: false", "\n".join(block), "%s:%d" % (f.name, i + 1))

    def test_pyflakes_is_pinned(self):
        self.assertRegex((ROOT / "pyproject.toml").read_text(encoding="utf-8"), r'"pyflakes==\d+\.\d+\.\d+')
        lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
        self.assertRegex(lock, r'name = "pyflakes"\nversion = "\d+\.\d+\.\d+"')
        for f in WORKFLOWS:
            text = f.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"uvx\s+pyflakes(?!==)", f.name)       # an unpinned latest
            if "pyflakes" in text:
                self.assertIn("uv sync --locked --only-group dev", text)

    def test_release_builds_are_locked_and_artifacts_kept_14_days(self):
        text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        builds = re.findall(r"^\s*npx tauri build .*$", text, re.M)
        self.assertEqual(len(builds), 2)
        for line in builds:
            self.assertTrue(line.rstrip().endswith("-- --locked"), line)
        self.assertEqual(re.findall(r"retention-days: (\d+)", text), ["14", "14"])

    def test_ci_runs_the_tray_app_tests_locked_on_windows_and_macos(self):
        text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("run: cargo test --locked", text)
        self.assertIn("working-directory: desktop/src-tauri", text)
        job = text.split("\n  tray:\n", 1)[1].split("\n  lint:\n", 1)[0]
        self.assertIn("os: [windows-latest, macos-15]", job)


if __name__ == "__main__":
    unittest.main()
