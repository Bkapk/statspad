# SPDX-License-Identifier: AGPL-3.0-or-later
"""W5 tests: the platform adapters (statspad/platform). Which adapter runs where, and the macOS adapter's commands and
parsing, with sys.platform, subprocess and pyobjc replaced: these run on Windows and never call osascript, pgrep,
launchctl or Quartz for real, and never write outside a temp folder.
Run: .venv\\Scripts\\python -m unittest -v tests.test_platform"""
import ast
import asyncio
import contextlib
import io
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from statspad import cli, modules, onboard, pairing, pc, platform, server
from statspad.platform import macos, other, windows

CFG = {"lhm_url": "", "actions": [], "location": None, "markets": [], "usage": False, "media": True,
       "assistant": {"enabled": False, "actions": []}}


class Run:
    """Stands in for subprocess.run: records each command and answers from a table (first word -> result)."""

    def __init__(self, answers=None):
        self.calls, self.answers = [], answers or {}

    def __call__(self, cmd, **kw):
        self.calls.append(list(cmd))
        a = self.answers.get(cmd[0], (0, "", ""))
        if callable(a):
            a = a(cmd)
        if isinstance(a, BaseException):
            raise a
        code, out, err = a
        return subprocess.CompletedProcess(cmd, code, out, err)


class Launchd:
    """A stand-in launchctl with state: `print gui/501/statspad` exits 0 while loaded and 113 ("Could not find
    service") when not; any other target is not found. load and unload change it only when they succeed. A verb set
    to a (code, out, err) result or an exception answers that instead (and changes nothing)."""
    TARGET = "gui/501/statspad"

    def __init__(self, loaded=False, **faults):
        self.loaded, self.faults, self.calls = loaded, faults, []

    def run(self, cmd, **kw):
        self.calls.append(list(cmd))
        verb = cmd[1]
        if verb in self.faults:
            f = self.faults[verb]
            if isinstance(f, BaseException):
                raise f
            return subprocess.CompletedProcess(cmd, *f)
        if verb == "print":
            if self.loaded and cmd[2:] == [self.TARGET]:
                return subprocess.CompletedProcess(cmd, 0, "gui/501/statspad = {\n\tstate = waiting\n}\n", "")
            return subprocess.CompletedProcess(cmd, 113, "", 'Could not find service "statspad" in domain for user '
                                                             'gui: 501\n')
        if verb == "list":                                 # never asked; a table no parser should have to trust
            return subprocess.CompletedProcess(cmd, 0, "PID\tStatus\n\x00 garbled", "")
        self.loaded = verb == "load"
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def verbs(self):
        return [c[1] for c in self.calls]


def on_mac():
    """sys.platform reads "darwin" for the code under test; without a FAKE_PC override."""
    stack = contextlib.ExitStack()
    stack.enter_context(mock.patch.object(sys, "platform", "darwin"))
    env = {k: v for k, v in os.environ.items() if k not in ("STATSPAD_FAKE_PC", "DECK_FAKE_PC")}
    stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
    return stack


def fake_pyobjc(trusted):
    """Quartz and ApplicationServices as tiny stand-ins; AXIsProcessTrusted answers `trusted`."""
    posted, fields = [], []
    loc = types.SimpleNamespace(x=50.0, y=50.0)
    q = types.SimpleNamespace(
        kCGHIDEventTap=0, kCGEventMouseMoved=5, kCGMouseButtonLeft=0, kCGMouseButtonRight=1,
        kCGEventLeftMouseDown=1, kCGEventLeftMouseUp=2, kCGEventRightMouseDown=3, kCGEventRightMouseUp=4,
        kCGMouseEventClickState=1, kCGScrollEventUnitPixel=0,
        CGEventCreate=lambda src: "now", CGEventGetLocation=lambda ev: loc,
        CGMainDisplayID=lambda: 1,
        CGDisplayBounds=lambda d: types.SimpleNamespace(origin=types.SimpleNamespace(x=0, y=0),
                                                        size=types.SimpleNamespace(width=100, height=80)),
        CGEventCreateMouseEvent=lambda src, kind, at, btn: {"kind": kind, "at": tuple(at), "btn": btn},
        CGEventSetIntegerValueField=lambda ev, f, v: (ev.__setitem__("click", v), fields.append(v)),
        CGEventCreateScrollWheelEvent=lambda src, unit, n, y, x: {"scroll": (y, x)},
        CGEventCreateKeyboardEvent=lambda src, key, down: {"key": down},
        CGEventKeyboardSetUnicodeString=lambda ev, n, s: ev.__setitem__("text", (n, s)),
        CGEventPost=lambda tap, ev: posted.append(ev))
    ax = types.SimpleNamespace(AXIsProcessTrusted=lambda: trusted)
    return mock.patch.dict(sys.modules, {"Quartz": q, "ApplicationServices": ax}), q, posted


class Selection(unittest.TestCase):
    def test_each_os_gets_its_adapter(self):
        self.assertIs(platform.features("win32"), windows)
        self.assertIs(platform.features("darwin"), macos)
        self.assertIs(platform.features("linux"), other)
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertIs(platform.features(), macos)
        self.assertIs(platform.features(), windows if sys.platform == "win32" else platform.features(sys.platform))

    def test_every_adapter_has_the_same_functions(self):
        names = ("NAME", "KEYCHAIN", "AUDIO_NEEDS", "audio_backend", "windows_backend", "clipboard_backend",
                 "input_backend", "media_backend", "gpu_sources", "press", "lock", "autostart")
        for mod in (windows, macos, other):
            for n in names:
                self.assertTrue(hasattr(mod, n), (mod.__name__, n))

    def test_modules_on_a_mac(self):
        app = server.make_app(CFG, tempfile.mkdtemp())
        with mock.patch.object(app["remote"], "reason", None):
            for mid in ("system", "weather", "media", "remote", "clock", "todos"):
                self.assertIsNone(modules.support(app, modules.BY_ID[mid], "darwin"), mid)
        for mid in ("macros", "windows", "clipboard", "uptime", "mcp"):
            self.assertIsNone(modules.support(app, modules.BY_ID[mid], "darwin"), mid)

    def test_keychain_messages_name_this_os_keychain(self):
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertIn("macOS Keychain", str(pairing.NoKeychain()))
            msg = str(pairing.KeychainUnavailable(OSError()))
            self.assertIn("macOS Keychain", msg)
            self.assertIn("back in to macOS", msg)
        with mock.patch.object(sys, "platform", "win32"):
            self.assertIn("(Windows Credential Manager)", str(pairing.NoKeychain()))


class WindowsUnchanged(unittest.TestCase):
    """The server's Windows calls now go through platform/windows.py with the same arguments."""

    def test_keys_and_lock_go_through_the_adapter(self):
        with mock.patch.object(windows, "press") as press, mock.patch.object(windows, "lock") as lock, \
                mock.patch.object(sys, "platform", "win32"):
            server.press([0x5B, 0x44])
            server.lock_workstation()
        press.assert_called_once_with([0x5B, 0x44], server.EXTENDED)
        lock.assert_called_once_with()

    def test_extended_keys_get_the_extended_flag(self):
        sent = []
        user32 = types.SimpleNamespace(keybd_event=lambda vk, scan, flags, extra: sent.append((vk, flags)))
        with mock.patch.object(windows.ctypes, "windll", types.SimpleNamespace(user32=user32), create=True):
            windows.press([0x11, 0x25], server.EXTENDED)       # ctrl + left arrow
        self.assertEqual(sent, [(0x11, 0), (0x25, 1), (0x25, 3), (0x11, 2)])

    def test_windows_lists_both_gpu_sources(self):
        self.assertEqual(windows.gpu_sources(), ("nvml", "lhm"))

    def test_every_adapter_has_the_same_functions(self):
        names = ("audio_backend", "windows_backend", "clipboard_backend", "input_backend", "media_backend",
                 "speech_engine", "boost_thread", "gpu_sources", "press", "lock", "autostart")
        for a in (windows, macos, other):
            self.assertEqual([n for n in names if not callable(getattr(a, n, None))], [], a.__name__)
        self.assertFalse(other.media_backend().available)
        self.assertIsNone(other.boost_thread())
        self.assertRaises(OSError, other.speech_engine)


NATIVE = re.compile(r"^(winrt|comtypes|pycaw|win32\w*|pywintypes|pythoncom|Quartz|AppKit|ApplicationServices|Foundation"
                    r"|objc|ctypes\.wintypes)(\.|$)")
NATIVE_ATTRS = {"windll", "WinDLL", "oledll", "OleDLL", "WINFUNCTYPE", "wintypes"}


def native_uses(name, text):
    """Native OS imports and calls in one file: imports of winrt, comtypes, pycaw, win32*, pyobjc (Quartz, AppKit...),
    ctypes.windll / WinDLL / wintypes, and import_module / __import__ of those by name."""
    out = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names if NATIVE.match(a.name)]
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods = [node.module] + ["%s.%s" % (node.module, a.name) for a in node.names]
            out += [m for m in mods[:1] if NATIVE.match(m)] or [m for m in mods[1:] if NATIVE.match(m)]
        elif isinstance(node, ast.Attribute) and node.attr in NATIVE_ATTRS:
            out.append(node.attr)
        elif isinstance(node, ast.Name) and node.id in NATIVE_ATTRS:
            out.append(node.id)
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", None)) in (
                "import_module", "__import__") and node.args and isinstance(node.args[0], ast.Constant) \
                and isinstance(node.args[0].value, str) and NATIVE.match(node.args[0].value):
            out.append(node.args[0].value)
    return ["%s: %s" % (name, u) for u in out]


class PlatformBoundary(unittest.TestCase):
    """Native OS code lives only in statspad/platform/; everything else is platform-neutral."""

    def sources(self):
        root = Path(pc.__file__).parent
        return {str(p.relative_to(root)).replace(os.sep, "/"): p.read_text(encoding="utf-8")
                for p in root.rglob("*.py")}

    def test_no_native_call_outside_statspad_platform(self):
        found = [u for f, t in self.sources().items() if not f.startswith("platform/") for u in native_uses(f, t)]
        self.assertEqual(found, [])

    def test_the_platform_folder_is_where_they_are(self):
        found = [u for f, t in self.sources().items() if f.startswith("platform/") for u in native_uses(f, t)]
        for f in ("platform/windows_pc.py", "platform/windows_media.py", "platform/windows_input.py",
                  "platform/windows_tts.py", "platform/macos.py"):
            self.assertTrue([u for u in found if u.startswith(f + ":")], f)

    def test_injections_fail_it(self):
        for code in ("import winrt.windows.media", "from pycaw.pycaw import AudioUtilities", "import comtypes",
                     "import win32gui", "from Quartz import CGEventPost", "import AppKit",
                     "import ctypes\nctypes.windll.user32.MessageBeep(0)", "from ctypes import wintypes",
                     "import importlib\nimportlib.import_module('winrt.windows.foundation')"):
            self.assertTrue(native_uses("pc.py", code), code)
        self.assertEqual(native_uses("pc.py", "import ctypes\nimport threading\nfrom PIL import Image"), [])


class MacVolume(unittest.TestCase):
    def test_reads_and_sets_through_osascript(self):
        run = Run({"osascript": (0, "62,false\n", "")})
        with mock.patch.object(macos, "RUN", run):
            a = pc.Audio(macos.MacAudio())
            self.assertEqual(a.state(), {"volume": 62, "muted": False, "outputs": []})
            a.set_volume(40)
            a.set_mute(True)
        scripts = [c[2] for c in run.calls]
        self.assertTrue(all(c[:2] == ["osascript", "-e"] for c in run.calls))
        self.assertIn("set volume output volume 40", scripts)
        self.assertIn("set volume output muted true", scripts)
        self.assertEqual(scripts[0], macos.VOLUME_GET)

    def test_the_rules_still_apply(self):
        run = Run({"osascript": (0, "5,false", "")})
        with mock.patch.object(macos, "RUN", run):
            a = pc.Audio(macos.MacAudio())
            for bad in (101, -1, True, "50"):
                self.assertRaises(ValueError, a.set_volume, bad)
            self.assertRaises(ValueError, a.set_default, "anything")       # no output switching on macOS
        self.assertEqual(run.calls, [])

    def test_parsing(self):
        self.assertEqual(macos.parse_volume("62,false"), {"volume": 62, "muted": False})
        self.assertEqual(macos.parse_volume("100,true"), {"volume": 100, "muted": True})
        self.assertEqual(macos.parse_volume("missing value,false"), {"volume": 0, "muted": False})
        self.assertEqual(macos.parse_volume(""), {"volume": 0, "muted": False})

    def test_an_applescript_error_is_an_oserror(self):
        with mock.patch.object(macos, "RUN", Run({"osascript": (1, "", "execution error: -1743")})):
            with self.assertRaisesRegex(OSError, "-1743"):
                macos.MacAudio().get()
        with mock.patch.object(macos, "RUN", Run({"osascript": subprocess.TimeoutExpired("osascript", 3)})):
            self.assertRaises(OSError, macos.MacAudio().get)

    def test_pc_make_on_a_mac(self):
        real_mac = sys.platform == "darwin"
        with on_mac(), mock.patch.object(macos, "has_osascript", lambda: True):
            audio, wins, clip = pc.make()
        self.assertIsInstance(audio.b, macos.MacAudio)
        if real_mac:                                    # P4: the window switcher and clipboard on a Mac
            self.assertIsInstance(wins, pc.Windows)
            self.assertIsInstance(clip, pc.Clipboard)
        else:                                           # their macOS backends need the Mac's own frameworks
            self.assertEqual((wins, clip), (None, None))


class MacMedia(unittest.TestCase):
    SPOTIFY = "playing\nSong\nArtist\nAlbum\n12,5\n200000"         # position with a decimal comma; ms duration

    def media(self, players, out):
        run = Run({"pgrep": lambda c: (0 if c[-1] in players else 1, "", ""), "osascript": out})
        return run, mock.patch.object(macos, "RUN", run)

    def test_reads_spotify(self):
        run, p = self.media({"Spotify"}, (0, self.SPOTIFY, ""))
        with p:
            snap = asyncio.run(macos.MacMedia(clock=lambda: 7.0).read())
        self.assertEqual(snap, {"type": "media", "app": "Spotify", "title": "Song", "artist": "Artist", "album": "Album",
                                "status": "playing", "pos": 12.5, "dur": 200.0, "can_seek": True, "can_next": True,
                                "can_prev": True, "art": None, "art_color": None, "at": 7.0})
        self.assertIn(["pgrep", "-x", "Music"], run.calls)            # asked, not running: no AppleScript for it
        self.assertEqual([c[2] for c in run.calls if c[0] == "osascript"], [macos.TRACK % "Spotify"])

    def test_music_durations_are_seconds(self):
        _, p = self.media({"Music"}, (0, "paused\nT\nA\nL\n30.0\n180.5", ""))
        with p:
            snap = asyncio.run(macos.MacMedia().read())
        self.assertEqual((snap["app"], snap["status"], snap["pos"], snap["dur"]), ("Apple Music", "paused", 30.0, 180.5))

    def test_nothing_running_or_stopped_is_no_app(self):
        run, p = self.media(set(), (0, "", ""))
        with p:
            self.assertEqual(asyncio.run(macos.MacMedia().read()), {"type": "media", "app": None})
        self.assertFalse([c for c in run.calls if c[0] == "osascript"])   # never opens a player
        _, p = self.media({"Spotify"}, (0, "stopped", ""))
        with p:
            self.assertEqual(asyncio.run(macos.MacMedia().read())["app"], None)

    def test_no_automation_permission_is_no_app(self):
        _, p = self.media({"Spotify"}, (1, "", "Not authorized to send Apple events to Spotify. (-1743)"))
        with p:
            self.assertEqual(asyncio.run(macos.MacMedia().read()), {"type": "media", "app": None})

    def test_commands(self):
        run, p = self.media({"Spotify"}, (0, self.SPOTIFY, ""))
        with p:
            m = macos.MacMedia()
            for op in ("play_pause", "next", "prev"):
                self.assertTrue(asyncio.run(m.command(op)))
            self.assertTrue(asyncio.run(m.command("seek", 42)))
            self.assertFalse(asyncio.run(m.command("seek", -1)))
            self.assertFalse(asyncio.run(m.command("seek", True)))
            self.assertFalse(asyncio.run(m.command("quit")))
        sent = [c[2] for c in run.calls if c[0] == "osascript" and c[2].startswith("tell application \"Spotify\" to")]
        self.assertEqual(sent, ['tell application "Spotify" to playpause', 'tell application "Spotify" to next track',
                                'tell application "Spotify" to previous track',
                                'tell application "Spotify" to set player position to 42.0'])

    def test_a_player_quit_since_the_last_read_gets_no_command(self):
        # Spotify was read last, then quit; a press must not address (and so reopen) it
        run, p = self.media(set(), (0, self.SPOTIFY, ""))
        with p:
            m = macos.MacMedia()
            m.current = ("Spotify", "ms")
            self.assertFalse(asyncio.run(m.command("play_pause")))
            self.assertFalse(asyncio.run(m.command("seek", 10)))
        self.assertIn(["pgrep", "-x", "Spotify"], run.calls)
        self.assertEqual([c for c in run.calls if c[0] == "osascript"], [], "no AppleScript to a player that quit")
        self.assertIsNone(m.current)
        # quit Spotify, Music still running: the press goes to Music
        run, p = self.media({"Music"}, (0, "playing\nT\nA\nL\n3.0\n100.0", ""))
        with p:
            m = macos.MacMedia()
            m.current = ("Spotify", "ms")
            self.assertTrue(asyncio.run(m.command("next")))
        self.assertEqual([c[2] for c in run.calls if c[0] == "osascript" and c[2].endswith(" to next track")],
                         ['tell application "Music" to next track'])
        self.assertFalse([c for c in run.calls if c[0] == "osascript" and "Spotify" in c[2]])

    def test_the_media_task_runs_it(self):
        with on_mac():
            app = server.make_app(CFG, tempfile.mkdtemp())
        self.assertIsInstance(app["media"], macos.MacMedia)
        self.assertTrue(app["media"].available)


class MacRemote(unittest.TestCase):
    def test_without_accessibility_remote_is_unsupported_with_the_reason(self):
        p, _, _ = fake_pyobjc(trusted=False)
        with p, on_mac():
            self.assertEqual(macos.input_backend(), (None, macos.ACCESSIBILITY))
            app = server.make_app(CFG, tempfile.mkdtemp())
            r = app["remote"]
            self.assertEqual((r.b, r.reason, r.state()["available"]), (None, macos.ACCESSIBILITY, False))
            self.assertEqual(modules.support(app, modules.BY_ID["remote"]), macos.ACCESSIBILITY)
            self.assertFalse(modules.is_on(app, "remote"))
            st = {m["id"]: m for m in modules.status(app)}["remote"]
            self.assertEqual((st["supported"], st["reason"]), (False, macos.ACCESSIBILITY))
            with self.assertRaisesRegex(ValueError, "Accessibility"):
                r.turn_on("screen", 2)
            self.assertIn("Accessibility", "".join(macos.ACCESSIBILITY))

    def test_without_pyobjc_it_says_so(self):
        with mock.patch.dict(sys.modules, {"Quartz": None}):
            self.assertEqual(macos.input_backend(), (None, "Needs the pyobjc Quartz package"))
        with mock.patch.dict(sys.modules, {"ApplicationServices": None}):
            self.assertFalse(macos.accessibility_ok())

    def test_with_accessibility_events_are_posted(self):
        p, q, posted = fake_pyobjc(trusted=True)
        with p, on_mac():
            backend, reason = macos.input_backend()
            self.assertIsNone(reason)
            backend.move(500, -500)                     # clamped to the 100 x 80 display
            backend.click("left", 2)
            backend.scroll(240, 0)                      # two wheel notches
            backend.type("hi")
            app = server.make_app(dict(CFG, remote=True), tempfile.mkdtemp())
            self.assertIsInstance(app["remote"].b, macos.QuartzInput)
            self.assertIsNone(modules.support(app, modules.BY_ID["remote"]))
            app["remote"].glide = None
        self.assertEqual(posted[0], {"kind": q.kCGEventMouseMoved, "at": (99, 0), "btn": q.kCGMouseButtonLeft})
        self.assertEqual([e["click"] for e in posted[1:5]], [1, 1, 2, 2])           # 2 = a double click
        self.assertEqual(posted[5], {"scroll": (20, 0)})
        self.assertEqual([e.get("text") for e in posted[6:]], [(2, "hi"), (2, "hi")])

    def test_an_emoji_at_the_chunk_edge_is_never_split(self):
        # 19 letters and an emoji: the cut at 20 UTF-16 units fell inside the emoji's surrogate pair
        p, _, posted = fake_pyobjc(trusted=True)
        text = "a" * 19 + "\U0001F44D" + "b" * 25 + "é\U0001F600"
        with p, on_mac():
            backend, _ = macos.input_backend()
            backend.type(text)
        sent = [e["text"] for e in posted if e.get("key") is True]
        self.assertEqual("".join(s for _, s in sent), text)
        for n, s in sent:
            self.assertLessEqual(n, 20)
            self.assertEqual(n, len(s.encode("utf-16-le")) // 2)
            s.encode("utf-8")                         # raises on a lone surrogate
        self.assertEqual(sent[0], (19, "a" * 19))

    def test_config_off_wins_over_the_permission(self):
        p, _, _ = fake_pyobjc(trusted=False)
        with p, on_mac():
            app = server.make_app(dict(CFG, remote=False), tempfile.mkdtemp())
        self.assertEqual(modules.support(app, modules.BY_ID["remote"], "darwin"), "Turned off in config.json")


class MacAutostart(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.data = self.home / "data"
        self.env = mock.patch.dict(os.environ, {"STATSPAD_DATA": str(self.data)})
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop("STATSPAD_CONFIG", None)
        os.environ.pop("STATSPAD_PORT", None)

    def test_the_plist(self):
        d = plistlib.loads(macos.plist("/usr/bin/python3", ["-m", "statspad", "run", "--data", "/d"], "/d", "/d/l.log"))
        self.assertEqual(d["Label"], "statspad")
        self.assertEqual(d["ProgramArguments"], ["/usr/bin/python3", "-m", "statspad", "run", "--data", "/d"])
        self.assertIs(d["RunAtLoad"], True)
        self.assertIs(d["KeepAlive"], False)              # `statspad stop` stays stopped
        self.assertEqual(d["LimitLoadToSessionType"], "Aqua")
        self.assertEqual(d["EnvironmentVariables"], {"STATSPAD_NO_BROWSER": "1"})
        self.assertEqual((d["StandardOutPath"], d["StandardErrorPath"]), ("/d/l.log", "/d/l.log"))

    def test_on_writes_and_loads_off_unloads_and_removes(self):
        d = Launchd()
        la = macos.LaunchAgent(home=self.home, run=d.run, python="/py", uid=501)
        self.assertTrue(la.get().is_absent)
        self.assertTrue(la.set(True).is_ok)
        self.assertEqual(la.path, self.home / "Library" / "LaunchAgents" / "statspad.plist")
        p = plistlib.loads(la.path.read_bytes())
        self.assertEqual(p["ProgramArguments"], ["/py", "-m", "statspad", "run", "--data", str(self.data.resolve())])
        self.assertEqual(d.verbs(), ["load", "print"])                # loaded, and launchd confirms it
        self.assertEqual(d.calls[1], ["launchctl", "print", "gui/501/statspad"])
        self.assertTrue(la.get().is_ok)
        self.assertTrue(la.set(False).is_ok)
        self.assertEqual(d.verbs()[2:], ["print", "unload", "print"]) # loaded? unload, confirmed gone
        self.assertFalse(la.path.exists())
        self.assertTrue(la.set(False).is_absent)                    # already off: nothing asked, nothing removed
        self.assertEqual(len(d.calls), 5)

    def test_the_plist_is_written_0644_whatever_the_umask(self):
        # (Windows has no POSIX modes, so the call itself is checked)
        la = macos.LaunchAgent(home=self.home, run=Launchd().run, python="/py", uid=501)
        real = os.chmod
        with mock.patch.object(macos.os, "chmod", side_effect=real) as chmod:
            self.assertTrue(la.set(True).is_ok)
        chmod.assert_called_once_with(la.path.with_suffix(".tmp"), 0o644)

    def test_a_refused_unload_keeps_the_plist_and_fails(self):
        # launchctl refuses the unload: the job may still be loaded, so the plist stays for a retry
        d = Launchd(unload=(1, "", "Unload failed: 5: Input/output error"))
        la = macos.LaunchAgent(home=self.home, run=d.run, python="/py", uid=501)
        self.assertTrue(la.set(True).is_ok)
        r = la.set(False)
        self.assertTrue(r.is_failed)
        self.assertTrue(la.path.exists(), "plist kept")
        self.assertIn("Input/output error", r.reason)
        # the CLI says so and exits 1; setup's object fails the same way
        out = io.StringIO()
        with on_mac(), mock.patch.object(macos, "autostart", lambda: la), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["autostart", "off"]), 1)
            ob = onboard.Onboard({"pairing": None}, tempfile.mkdtemp(), str(self.home / "c.json"))
            self.assertTrue(ob.autostart.set(False).is_failed)
        self.assertIn("Autostart may still be on", out.getvalue())
        self.assertIn("Input/output error", out.getvalue())
        self.assertTrue(la.path.exists())

    def test_a_plist_that_isnt_loaded_is_just_removed(self):
        d = Launchd()
        la = macos.LaunchAgent(home=self.home, run=d.run, python="/py", uid=501)
        la.set(True)
        d.loaded = False                                            # launchctl print: 113, not found
        d.calls.clear()
        self.assertTrue(la.set(False).is_ok)
        self.assertFalse(la.path.exists())
        self.assertEqual(d.verbs(), ["print"])                      # no unload of a job that isn't there

    def test_pinned_config_and_port_like_the_windows_task(self):
        cfg = self.home / "my.json"
        with mock.patch.dict(os.environ, {"STATSPAD_CONFIG": str(cfg), "STATSPAD_PORT": "8799"}):
            la = macos.LaunchAgent(home=self.home, run=Launchd().run, python="/py", uid=501)
            la.set(True)
        args = plistlib.loads(la.path.read_bytes())["ProgramArguments"]
        self.assertEqual(args[1:4], ["-m", "statspad", "run"])
        self.assertIn("--config", args)
        self.assertEqual(args[args.index("--port") + 1], "8799")

    def test_a_refused_load_leaves_nothing_only_when_launchd_confirms_it_isnt_loaded(self):
        la = macos.LaunchAgent(home=self.home, run=Launchd(load=(5, "", "Load failed")).run, python="/py", uid=501)
        r = la.set(True)
        self.assertTrue(r.is_failed)
        self.assertIn("Load failed", r.reason)
        self.assertFalse(la.path.exists())                          # verified not loaded: removed
        # launchctl can't run at all: nothing confirms the job's state, so the plist stays and the reason says so
        la = macos.LaunchAgent(home=self.home, run=Run({"launchctl": OSError("no launchctl")}), python="/py", uid=501)
        r = la.set(True)
        self.assertTrue(r.is_failed)
        self.assertTrue(la.path.exists())
        self.assertIn("stays", r.reason)

    def test_setup_and_cli_use_it_on_a_mac(self):
        la = macos.LaunchAgent(home=self.home, run=Launchd().run, python="/py", uid=501)
        with on_mac(), mock.patch.object(macos, "autostart", lambda: la), \
                mock.patch.object(cli, "os_adapter", side_effect=AssertionError("no Task Scheduler on a Mac")):
            ob = onboard.Onboard({"pairing": None}, tempfile.mkdtemp(), str(self.home / "c.json"))
            self.assertIs(ob.autostart, la)
            with contextlib.redirect_stdout(open(os.devnull, "w")):
                self.assertEqual(cli.main(["autostart", "on"]), 0)
                self.assertTrue(la.path.exists())
                self.assertEqual(cli.main(["autostart", "off"]), 0)
        self.assertFalse(la.path.exists())


class MacRest(unittest.TestCase):
    def test_no_gpu_reader_runs_on_a_mac(self):
        app = server.make_app(dict(CFG, lhm_url="http://127.0.0.1:1/data.json"), tempfile.mkdtemp())
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(server, "Nvml", side_effect=AssertionError("NVML on a Mac")), \
                mock.patch.object(server, "fetch_gpu", side_effect=AssertionError("LHM on a Mac")):
            asyncio.run(asyncio.wait_for(server.gpu_loop(app), 2))     # returns at once: nothing to read
        self.assertIsNone(app["state"]["gpu"])

    def test_keys_and_lock_need_accessibility(self):
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(macos, "accessibility_ok", lambda: False):
            self.assertRaises(OSError, server.press, [0x41])
            self.assertRaises(OSError, server.lock_workstation)


PMSET = {
    "discharging": "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=4653155)\t85%; discharging; 4:32 "
                   "remaining present: true\n",
    "charging": "Now drawing from 'AC Power'\n -InternalBattery-0 (id=4653155)\t62%; charging; 1:05 remaining present: "
                "true\n",
    "charged": "Now drawing from 'AC Power'\n -InternalBattery-0 (id=4653155)\t100%; charged; 0:00 remaining present: "
               "true\n",
    "no_estimate": "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=4653155)\t97%; discharging; (no estimate) "
                   "present: true\n",
    "held": "Now drawing from 'AC Power'\n -InternalBattery-0 (id=4653155)\t80%; AC attached; not charging present: "
            "true\n",
    "no_battery": "Now drawing from 'AC Power'\n",
    "removed": "Now drawing from 'AC Power'\n -InternalBattery-0 (id=4653155)\t0%; AC attached; not charging present: "
               "false\n",
}


class MacBattery(unittest.TestCase):
    """The Mac's own battery from `pmset -g batt` (fixture text; pmset never runs here)."""
    def row(self, pct, charging, full, left):
        return {"id": "pc", "name": "This PC", "kind": "laptop", "pct": pct, "charging": charging, "full": full,
                "left": left, "source": "pmset"}

    def test_parses_each_state(self):
        self.assertEqual(macos.parse_pmset(PMSET["discharging"]), self.row(85, False, False, 4 * 60 + 32))
        self.assertEqual(macos.parse_pmset(PMSET["charging"]), self.row(62, True, False, None))
        self.assertEqual(macos.parse_pmset(PMSET["charged"]), self.row(100, False, True, None))
        self.assertEqual(macos.parse_pmset(PMSET["no_estimate"]), self.row(97, False, False, None))
        self.assertEqual(macos.parse_pmset(PMSET["held"]), self.row(80, False, False, None))   # optimised charging

    def test_no_battery_and_garbage_are_none(self):
        for out in (PMSET["no_battery"], "", None, "garbage\x00; 12%;", "-InternalBattery-0\tabc%; charging;",
                    "Now drawing from 'UPS Power'\n -CP1500PFCLCD (id=1)\t100%; charged; 0:00 remaining present: true"):
            self.assertIsNone(macos.parse_pmset(out), repr(out))
        for state in ("charged; 0:00 remaining", "discharging; 2:00 remaining"):          # 255 = unknown: never full
            out = "Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t255%%; %s present: true\n" % state
            self.assertIsNone(macos.parse_pmset(out), state)
        self.assertEqual(macos.parse_pmset(PMSET["no_estimate"].replace("97%", "0%"))["pct"], 0)

    def test_a_battery_that_is_not_present_is_no_battery(self):
        # "present: false" (removed or failed battery) showed as a 0 % row
        self.assertIsNone(macos.parse_pmset(PMSET["removed"]))
        self.assertIsNone(macos.parse_pmset(PMSET["discharging"].replace("present: true", "present: false")))

    def test_time_left_is_capped_at_48_hours_like_windows(self):
        def left(t):
            return macos.parse_pmset(PMSET["discharging"].replace("4:32", t))["left"]
        self.assertEqual((left("47:59"), left("48:00"), left("120:00"), left("0:01")), (47 * 60 + 59, None, None, 1))

    def test_runs_pmset_through_the_runner(self):
        run = Run({"pmset": (0, PMSET["discharging"], "")})
        with mock.patch.object(macos, "RUN", run):
            self.assertEqual(macos.pc_battery()["pct"], 85)
        self.assertEqual(run.calls, [["pmset", "-g", "batt"]])
        for answer in ((1, "", "pmset: error"), OSError("no pmset"), subprocess.TimeoutExpired("pmset", 3)):
            with mock.patch.object(macos, "RUN", Run({"pmset": answer})):
                self.assertIsNone(macos.pc_battery())

    def test_the_battery_tile_on_a_mac(self):
        from statspad import battery
        with on_mac(), mock.patch.object(platform, "in_demo", return_value=False), \
                mock.patch.object(battery, "AVAILABLE", True), \
                mock.patch.object(macos, "RUN", Run({"pmset": (0, PMSET["charging"], "")})):
            b = battery.make()
            with mock.patch.object(b, "_read_logi", side_effect=AssertionError("HID on a Mac")), \
                    mock.patch.object(b, "_read_sony", side_effect=AssertionError("HID on a Mac")):
                self.assertEqual(b.read(), [self.row(62, True, False, None)])
        with on_mac(), mock.patch.object(platform, "in_demo", return_value=False), \
                mock.patch.object(macos, "RUN", Run({"pmset": (0, PMSET["no_battery"], "")})):
            self.assertIsNone(battery.make())                 # a Mac mini: no tile data, as a desktop PC
            app = server.make_app(dict(CFG, battery=True), tempfile.mkdtemp())
            self.assertIsNone(app["battery"])
            self.assertEqual(modules.support(app, modules.BY_ID["battery"], "darwin"), "This Mac has no battery")


class MacKeys(unittest.TestCase):
    """A button's media and volume keys on a Mac: built and handed to a fake runner; nothing is pressed."""
    def keys(self, players, state="playing"):
        out = "%s\nT\nA\nL\n3.0\n100.0" % state
        run = Run({"pgrep": lambda c: (0 if c[-1] in players else 1, "", ""), "osascript": (0, out, "")})
        return run, mock.patch.object(macos, "RUN", run)

    def sent(self, run):
        reads = (macos.TRACK % "Spotify", macos.TRACK % "Music")       # MacMedia finding the player, not a key
        return [c[2] for c in run.calls if c[0] == "osascript" and c[2] not in reads]

    def test_volume_keys(self):
        run, p = self.keys(set())
        with p, mock.patch.object(macos, "post_nx", side_effect=AssertionError("no key event for volume")):
            for vk in (server.VOLUME["up"], server.VOLUME["down"], server.VOLUME["mute"]):
                macos.press([vk])
        self.assertEqual(self.sent(run), [macos.VOLUME_KEYS["vol_up"], macos.VOLUME_KEYS["vol_down"],
                                          macos.VOLUME_KEYS["mute"]])
        self.assertIn("+ 6", macos.VOLUME_KEYS["vol_up"])
        self.assertIn("if v > 100", macos.VOLUME_KEYS["vol_up"])
        self.assertIn("if v < 0", macos.VOLUME_KEYS["vol_down"])

    def test_media_keys_go_to_the_running_player(self):
        run, p = self.keys({"Spotify"})
        with p, mock.patch.object(macos, "post_nx", side_effect=AssertionError("a player is running")):
            for key in ("play_pause", "next", "prev", "stop"):
                macos.press([server.MEDIA[key]])
        self.assertEqual(self.sent(run), ['tell application "Spotify" to playpause',
                                          'tell application "Spotify" to next track',
                                          'tell application "Spotify" to previous track',
                                          'tell application "Spotify" to pause'])

    def test_no_player_running_sends_the_system_key(self):
        posted = []
        run, p = self.keys(set())
        with p, mock.patch.object(macos, "post_nx", posted.append):
            for key in ("play_pause", "next", "prev"):
                macos.press([server.MEDIA[key]])
            self.assertRaisesRegex(OSError, "No music player", macos.press, [server.MEDIA["stop"]])
        self.assertEqual(posted, [16, 17, 18])
        self.assertEqual([c for c in run.calls if c[0] == "osascript"], [], "no AppleScript: it would start a player")

    def test_other_keys_need_accessibility(self):
        with mock.patch.object(macos, "accessibility_ok", lambda: False):
            self.assertRaises(OSError, macos.press, [0x41])
            self.assertRaises(OSError, macos.press, [0x11, server.MEDIA["next"]])

    def test_system_key_event(self):
        self.assertEqual(macos.nx_data(16, True), 0x100A00)
        self.assertEqual(macos.nx_data(17, False), 0x110B00)
        made, posted = [], []

        class Ev:
            def __init__(self, a):
                self.a = a

            def CGEvent(self):
                return self.a

        appkit = types.SimpleNamespace(NSEvent=types.SimpleNamespace(
            otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_=lambda *a:
            made.append(a) or Ev(a)))
        quartz = types.SimpleNamespace(kCGHIDEventTap=0, CGEventPost=lambda tap, ev: posted.append((tap, ev)))
        with mock.patch.dict(sys.modules, {"AppKit": appkit, "Quartz": quartz}):
            with mock.patch.object(macos, "accessibility_ok", return_value=True):
                macos.post_nx(17)
            self.assertEqual([(a[0], a[6], a[7]) for a in made], [(14, 8, 0x110A00), (14, 8, 0x110B00)])
            self.assertEqual([ev[7] for _, ev in posted], [0x110A00, 0x110B00])
            with mock.patch.object(macos, "accessibility_ok", return_value=False):
                self.assertRaisesRegex(OSError, "Accessibility", macos.post_nx, 16)
        with mock.patch.dict(sys.modules, {"AppKit": None}):
            self.assertRaisesRegex(OSError, "pyobjc", macos.post_nx, 16)


if __name__ == "__main__":
    unittest.main()
