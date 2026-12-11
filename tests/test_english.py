# SPDX-License-Identifier: AGPL-3.0-or-later
"""Statspad 0.1 is English only, everywhere: no language switch, no other language's text in what people see, an
English-only installer. A settings.json from before keeps loading."""
import json
import re
import tempfile
import unicodedata
import unittest
from pathlib import Path

from statspad import settings

ROOT = Path(__file__).resolve().parent.parent
# What people read: the server's messages and CLI, the tray app, the installer, the pages and the docs they link to.
PRODUCT = ["statspad/**/*.py", "desktop/src-tauri/src/*.rs", "desktop/src-tauri/tauri.conf.json",
           "desktop/src-tauri/nsis/*", "desktop/ui/*.html", "web/*.html", "docs/*.md", "README.md"]
# English text may still carry a non-ASCII letter: a loanword, or a real place name in the place search's examples.
ALLOWED_WORDS = {"café", "Île-de-France"}
# Another language's own name or a speech locale means a language choice is still offered somewhere.
LANGUAGE_NAMES = re.compile(r"\b(Shqip|Deutsch|Español|Français|Italiano|Türkçe|sq-AL|de-DE|sq_AL|de_DE)\b")
# Known leftovers, as (file, word); empty now that the screen's Voice language row is gone.
PENDING = set()


def product_files():
    for pattern in PRODUCT:
        for p in sorted(ROOT.glob(pattern)):
            if p.is_file() and "__pycache__" not in p.parts:
                yield p


class EnglishOnly(unittest.TestCase):
    def test_no_other_language_in_what_people_read(self):
        bad = []
        for p in product_files():
            rel = p.relative_to(ROOT).as_posix()
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                words = [w for w in re.findall(r"\w[\w-]*", line)
                         if any(ord(c) > 127 and unicodedata.category(c).startswith("L") for c in w)]
                bad += ["%s:%d %s" % (rel, n, w) for w in words if w not in ALLOWED_WORDS]
                bad += ["%s:%d %s" % (rel, n, m) for m in LANGUAGE_NAMES.findall(line) if (rel, m) not in PENDING]
        self.assertEqual(bad, [])

    def test_the_scan_sees_the_product(self):
        files = {p.relative_to(ROOT).as_posix() for p in product_files()}
        for f in ("statspad/cli.py", "desktop/src-tauri/src/main.rs", "web/index.html", "docs/manual.md"):
            self.assertIn(f, files)

    def test_english_is_the_only_voice_language(self):
        self.assertEqual(settings.LANGS, ("en",))
        self.assertEqual(settings.validate_patch({"assistant": {"language": "en"}}), {"assistant": {"language": "en"}})
        for other in ("auto", "sq", "de", "fr"):
            with self.assertRaises(ValueError):
                settings.validate_patch({"assistant": {"language": other}})
        self.assertEqual(settings.defaults({"voice": {"language": "sq"}})["assistant"]["language"], "en")

    def test_an_older_settings_file_still_loads_in_english(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.json"
            path.write_text(json.dumps({"accent": "green", "assistant": {"language": "sq", "speak": False}}),
                            encoding="utf-8")
            s = settings.Settings({}, path)
        self.assertEqual(s.get("assistant", "language"), "en")
        self.assertEqual((s.get("accent"), s.get("assistant", "speak")), ("green", False))   # the rest is kept

    def test_the_installer_is_english_only(self):
        conf = json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
        nsis = conf["bundle"]["windows"]["nsis"]
        self.assertEqual(nsis["languages"], ["English"])
        self.assertIs(nsis["displayLanguageSelector"], False)
        self.assertNotIn("customLanguageFiles", nsis)

    def test_local_speech_is_english(self):
        src = (ROOT / "statspad/voice.py").read_text(encoding="utf-8")
        self.assertIn('"--language", "en"', src)
        self.assertNotIn('"--language", "auto"', src)


if __name__ == "__main__":
    unittest.main()
