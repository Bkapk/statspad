# SPDX-License-Identifier: AGPL-3.0-or-later
"""P4: macros with steps and a platform, the macOS adapters (a fake Quartz and AppKit stand in; nothing real is
pressed, opened or copied), per-OS example buttons, and the macro editor's backend routes (this PC's window only)."""
import io
import json
import sys
import threading
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from statspad import macros, onboard, server
from statspad.platform import macos
from tests.helpers import pair
from tests.test_setup import Base, H, LAN


class Fake:
    """A platform adapter for the steps: records what a step asked the OS to do."""

    def __init__(self):
        self.calls = []
        self.input_why = None

    def apps(self):
        return {"Safari": "/Applications/Safari.app"}

    def open_app(self, path):
        self.calls.append(("app", path))

    def open_url(self, url):
        self.calls.append(("url", url))

    def input_backend(self):
        if self.input_why:
            return None, self.input_why
        outer = self

        class B:
            def type(self, text):
                outer.calls.append(("text", text))
        return B(), None


def as_host(h, fake=None):
    """Run as if on this host ("win", "mac"); the adapter is `fake` when given."""
    ps = [mock.patch.object(macros, "here", lambda: h)]
    if fake is not None:
        ps.append(mock.patch.object(macros.platform, "features", lambda *a: fake))
    return ps


class Url(unittest.TestCase):
    def test_only_http_and_https_written_back_from_their_parts(self):
        self.assertEqual(macros.clean_url(" HTTPS://Example.com:8443/a b".replace(" b", "%20b")),
                         "https://example.com:8443/a%20b")
        self.assertEqual(macros.clean_url("http://[::1]:80/x?y=1#z"), "http://[::1]:80/x?y=1#z")
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "ftp://x.org", "-https://x.org", "--help",
                    "https://", "https://u:p@x.org", "http://x.org/a b", "http://x.org/\x00", "x.org", "",
                    "http://x.org\\evil", None, 5, "http://" + "a" * 3000):
            with self.assertRaises(ValueError, msg=repr(bad)[:40]):
                macros.clean_url(bad)


class Steps(unittest.TestCase):
    OPS = server._Ops

    def test_every_step_type_is_cleaned_to_its_own_fields(self):
        got = macros.clean_steps([
            {"type": "keys", "keys": "ctrl+shift+s", "x": 1}, {"type": "launch", "app": "Safari"},
            {"type": "url", "url": "https://example.org"}, {"type": "text", "text": "hi"},
            {"type": "media", "key": "next"}, {"type": "volume", "key": "mute"}, {"type": "wait", "ms": 250},
            {"type": "lock"}], self.OPS)
        self.assertEqual([s["type"] for s in got],
                         ["keys", "launch", "url", "text", "media", "volume", "wait", "lock"])
        self.assertNotIn("x", got[0])

    def test_caps(self):
        ok = {"type": "lock"}
        macros.clean_steps([ok] * 10, self.OPS)
        bad = ([ok] * 11, [], "x", [{"type": "text", "text": "a" * 501}], [{"type": "text", "text": ""}],
               [{"type": "wait", "ms": 5001}], [{"type": "wait", "ms": -1}], [{"type": "wait", "ms": True}],
               [{"type": "wait", "ms": 1.5}], [{"type": "wait", "ms": 5000}] * 3,   # 15 s in all
               [{"type": "shell", "cmd": "calc"}], [{"type": "keys", "keys": "ctrl+nope"}],
               [{"type": "media", "key": "eject"}], [{"type": "launch", "app": "-a"}],
               [{"type": "launch", "app": "x\ny"}], ["lock"])
        for steps in bad:
            with self.assertRaises(ValueError, msg=str(steps)[:50]):
                macros.clean_steps(steps, self.OPS)
        macros.clean_steps([{"type": "text", "text": "a" * 500}, {"type": "wait", "ms": 5000},
                            {"type": "wait", "ms": 5000}], self.OPS)             # exactly the limits

    def test_old_entries_read_as_one_step_and_stay_as_they_are(self):
        legacy = [{"id": "a", "type": "media", "key": "next"}, {"id": "b", "type": "hotkey", "keys": "ctrl+alt+m"},
                  {"id": "c", "type": "lock"}, {"id": "d", "type": "hotkey", "keys": "Win + L"},
                  {"id": "e", "type": "launch", "path": "notepad.exe", "args": ["x"]},
                  {"id": "f", "type": "volume", "key": "up"}]
        with as_host("win")[0]:                          # b, d, e are Windows entries: a Mac doesn't load them
            acts = server.load_actions({"actions": legacy})
        self.assertEqual([acts[i]["steps"][0]["type"] for i in "abcdef"],
                         ["media", "keys", "lock", "lock", "launch", "volume"])
        self.assertEqual([acts[i]["platform"] for i in "abcdef"], ["any", "win", "any", "win", "win", "any"])  # 0.9.0 media
        self.assertEqual([acts[i]["risky"] for i in "abcdef"], [False, True, False, False, True, False])
        self.assertEqual(legacy[4], {"id": "e", "type": "launch", "path": "notepad.exe", "args": ["x"]})

    def test_the_platform_decides_what_a_host_loads(self):
        cfg = {"actions": [{"id": "old", "type": "media", "key": "next"},
                           {"id": "w", "platform": "win", "steps": [{"type": "lock"}]},
                           {"id": "m", "platform": "mac", "steps": [{"type": "keys", "keys": "cmd+space"}]},
                           {"id": "any", "platform": "any", "steps": [{"type": "wait", "ms": 1}]}]}
        for host, want in (("win", {"old", "w", "any"}), ("mac", {"old", "m", "any"}), ("linux", {"old", "any"})):
            with as_host(host)[0]:
                self.assertEqual(set(server.load_actions(cfg)), want, host)
        with self.assertRaises(SystemExit):
            server.load_actions({"actions": [{"id": "z", "platform": "amiga", "steps": [{"type": "lock"}]}]})
        with self.assertRaises(SystemExit):                                       # a bad entry for another OS too
            with as_host("win")[0]:
                server.load_actions({"actions": [{"id": "z", "platform": "mac", "steps": [{"type": "x"}]}]})

    def test_a_duplicate_id_on_one_host_is_refused_but_two_hosts_may_share_one(self):
        two = [{"id": "lock", "platform": "win", "steps": [{"type": "lock"}]},
               {"id": "lock", "platform": "mac", "steps": [{"type": "lock"}]}]
        with as_host("mac")[0]:
            self.assertIn("lock", server.load_actions({"actions": two}))
        with as_host("mac")[0], self.assertRaises(SystemExit):
            server.load_actions({"actions": two + [{"id": "lock", "platform": "any", "steps": [{"type": "lock"}]}]})

    def test_steps_run_in_order_through_the_adapter(self):
        fake, pressed = Fake(), []
        cfg = {"actions": [{"id": "m", "platform": "mac", "steps": [
            {"type": "keys", "keys": "cmd+shift+4"}, {"type": "launch", "app": "Safari"},
            {"type": "url", "url": "https://example.org/a?b=1"}, {"type": "text", "text": "hello"},
            {"type": "wait", "ms": 0}, {"type": "media", "key": "next"}, {"type": "lock"}]}]}
        locks = []
        ps = as_host("mac", fake) + [mock.patch.object(server, "press", pressed.append),
                                     mock.patch.object(server, "LOCK", lambda: locks.append(1))]
        for p in ps:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in ps])
        self.assertEqual(server.do_action(server.load_actions(cfg), {"action": "m"}, "s1"), (True, None))
        self.assertEqual(pressed, [[0x5B, 0x10, ord("4")], [0xB0]])
        self.assertEqual(locks, [1])
        self.assertEqual(fake.calls, [("app", "/Applications/Safari.app"), ("url", "https://example.org/a?b=1"),
                                      ("text", "hello")])

    def test_win_l_in_a_keys_step_is_the_lock_call(self):
        pressed, locks = [], []                         # on Windows (a Mac stops a Win key: RunnerRules)
        with mock.patch.object(server, "press", pressed.append), mock.patch.object(server, "LOCK",
                                                                                   lambda: locks.append(1)),                 as_host("win")[0]:
            server.do_action(server.load_actions({"actions": [
                {"id": "l", "platform": "any", "steps": [{"type": "keys", "keys": "win+l"}]}]}), {"action": "l"})
        self.assertEqual((pressed, locks), ([], [1]))

    def test_an_app_that_isnt_installed_fails_and_text_never_reaches_the_log(self):
        fake = Fake()
        fake.input_why = "Needs Accessibility permission"
        cfg = {"actions": [{"id": "t", "platform": "any", "steps": [{"type": "text", "text": "TOPSECRET-pw"}]},
                           {"id": "a", "platform": "any", "steps": [{"type": "launch", "app": "Nope"}]}]}
        for p in as_host("mac", fake):
            p.start()
            self.addCleanup(p.stop)
        buf = io.StringIO()
        acts = server.load_actions(cfg)
        with redirect_stdout(buf):
            self.assertEqual(server.do_action(acts, {"action": "t"}), (False, "accessibility"))
            self.assertEqual(server.do_action(acts, {"action": "a"}), (False, "action failed"))
        self.assertNotIn("TOPSECRET", buf.getvalue())
        self.assertIn("Accessibility", buf.getvalue())
        self.assertEqual(fake.calls, [])
        # only id, label, group and icon go to a screen
        shown = json.dumps({k: acts["t"][k] for k in ("id", "label", "group", "icon")})
        self.assertNotIn("TOPSECRET", shown)


class Gate(unittest.TestCase):
    def test_a_second_macro_is_refused_while_one_runs(self):
        g, hold, started = macros.Gate(), threading.Event(), threading.Event()
        out = []

        def slow():
            started.set()
            hold.wait(5)
        t = threading.Thread(target=lambda: out.append(g.run("a", slow)))
        t.start()
        self.assertTrue(started.wait(5))
        self.assertEqual(g.run("b", lambda: out.append("ran")), (False, "another button is still running"))
        hold.set()
        t.join(5)
        self.assertEqual(out, [(True, None)])
        self.assertEqual(g.run("b", lambda: None), (True, None))              # free again, also after a raise
        with self.assertRaises(ZeroDivisionError):
            g.run("b", lambda: 1 / 0)
        self.assertEqual(g.run("b", lambda: None), (True, None))

    def test_one_screen_can_only_press_so_often(self):
        now = [0.0]
        g = macros.Gate(per=3, span=10, clock=lambda: now[0])
        self.assertEqual([g.run("s1", lambda: None)[0] for _ in range(4)], [True, True, True, False])
        self.assertTrue(g.run("s2", lambda: None)[0])                         # another screen isn't held back
        now[0] = 11
        self.assertTrue(g.run("s1", lambda: None)[0])


# ---------- the Mac adapters, against a fake Quartz and AppKit ----------
def fake_quartz(infos):
    q = types.SimpleNamespace(kCGWindowListOptionOnScreenOnly=1, kCGWindowListExcludeDesktopElements=16,
                              kCGNullWindowID=0, kCGHIDEventTap=0, posted=[], flags=[])
    q.CGWindowListCopyWindowInfo = lambda opts, wid: infos
    q.CGEventCreateKeyboardEvent = lambda src, code, down: {"code": code, "down": down}
    q.CGEventSetFlags = lambda ev, f: ev.__setitem__("flags", f)
    q.CGEventPost = lambda tap, ev: q.posted.append(dict(ev))
    return q


def win(num, owner, pid, title=None, layer=0, w=800, h=600, alpha=1.0):
    d = {"kCGWindowNumber": num, "kCGWindowOwnerName": owner, "kCGWindowOwnerPID": pid, "kCGWindowLayer": layer,
         "kCGWindowAlpha": alpha, "kCGWindowBounds": {"Width": w, "Height": h}}
    if title is not None:
        d["kCGWindowName"] = title
    return d


def fake_appkit(front_pid, activated=None):
    class App:
        def __init__(self, pid):
            self.pid = pid

        def processIdentifier(self):
            return self.pid

        def activateWithOptions_(self, o):
            (activated if activated is not None else []).append((self.pid, o))
            return True

    class WS:
        @staticmethod
        def sharedWorkspace():
            return types.SimpleNamespace(frontmostApplication=lambda: App(front_pid))
    return types.SimpleNamespace(NSWorkspace=WS, NSRunningApplication=types.SimpleNamespace(
        runningApplicationWithProcessIdentifier_=lambda pid: App(pid) if pid != 999 else None))


class MacWindowList(unittest.TestCase):
    INFO = [win(11, "Safari", 100, "Docs"), win(12, "Safari", 100, "Mail"), win(13, "Dock", 5, "", layer=20),
            win(14, "Slack", 200, ""), win(15, "Slack", 200, ""), win(16, "Notes", 300, "Todo", w=10),
            win(17, "Finder", 400, "Home", alpha=0.0), win(18, "Window Server", 1, "x"), win(19, "Xcode", 500)]

    def test_lists_on_screen_layer_zero_windows_with_titles_or_one_row_per_app(self):
        b = macos.MacWindows(fake_quartz(self.INFO), fake_appkit(200))
        got = b.list()
        self.assertEqual([(w["id"], w["title"], w["app"], w["active"]) for w in got],
                         [(11, "Docs", "Safari", False), (12, "Mail", "Safari", False),
                          (14, "Slack", "Slack", True), (19, "Xcode", "Xcode", False)])
        self.assertTrue(all(w["min"] is False for w in got))

    def test_focus_activates_the_owner_of_a_listed_window_only(self):
        done = []
        b = macos.MacWindows(fake_quartz(self.INFO), fake_appkit(1, done))
        b.list()
        with mock.patch.object(macos, "accessibility_ok", lambda: False):
            self.assertTrue(b.focus(12))
            self.assertFalse(b.focus(4242))                                    # not in the list
        self.assertEqual(done, [(100, 2)])
        b.pids[77] = 999                                                       # an app that has quit
        self.assertFalse(b.focus(77))

    def test_only_a_window_in_a_fresh_list_can_be_focused_through_pc_windows(self):
        from statspad import pc
        w = pc.Windows(macos.MacWindows(fake_quartz(self.INFO), fake_appkit(1, [])))
        with mock.patch.object(macos, "accessibility_ok", lambda: False):
            self.assertTrue(w.focus(11))
            with self.assertRaises(ValueError):
                w.focus(18)                                                    # Window Server is never listed

    def test_nothing_here_can_trigger_the_screen_recording_prompt(self):
        src = (Path(macos.__file__)).read_text(encoding="utf-8")
        for name in ("CGRequestScreenCaptureAccess", "CGWindowListCreateImage", "CGDisplayCreateImage",
                     "ScreenCaptureKit"):
            self.assertNotIn(name, src)


class MacClipboardTest(unittest.TestCase):
    def pb(self, types_, text="hello"):
        pb = types.SimpleNamespace(n=3, text=text, set_to=None)
        pb.changeCount = lambda: pb.n
        pb.types = lambda: types_
        pb.stringForType_ = lambda t: pb.text
        pb.clearContents = lambda: setattr(pb, "n", pb.n + 1)
        pb.setString_forType_ = lambda s, t: (setattr(pb, "set_to", s), True)[1]
        ak = types.SimpleNamespace(NSPasteboardTypeString="public.utf8-plain-text",
                                   NSPasteboard=types.SimpleNamespace(generalPasteboard=lambda: pb))
        return macos.MacClipboard(ak), pb

    def test_text_in_and_out(self):
        c, pb = self.pb(["public.utf8-plain-text"])
        self.assertEqual((c.seq(), c.get()), (3, "hello"))
        c.set("new")
        self.assertEqual((pb.set_to, c.seq()), ("new", 4))

    def test_password_manager_items_read_as_empty(self):
        for t in ("org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType"):
            c, _ = self.pb(["public.utf8-plain-text", t], "hunter2")
            self.assertEqual(c.get(), "")

    def test_nothing_on_the_pasteboard(self):
        c, pb = self.pb(None, None)
        self.assertEqual(c.get(), "")


class MacKeys(unittest.TestCase):
    def test_key_codes_and_modifier_flags(self):
        self.assertEqual(macos.key_event([0x5B, 0x10, ord("4")]), (21, 0x100000 | 0x20000))      # Cmd+Shift+4
        self.assertEqual(macos.key_event([0x5B, 0x20]), (49, 0x100000))                           # Cmd+Space
        self.assertEqual(macos.key_event([0x11, 0x26]), (126, 0x40000))                           # Ctrl+Up
        self.assertEqual(macos.key_event([0x12, 0x70]), (122, 0x80000))                           # Option+F1
        self.assertEqual(macos.key_event([ord("A")])[0], 0)
        for bad in ([0x11], [0x2C], [ord("A"), ord("B")], []):                                    # no key, PrintScreen
            with self.assertRaises(OSError):
                macos.key_event(bad)
        for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":                                          # all different
            self.assertIn(ord(c), macos.KEYCODES)
        self.assertEqual(len(set(macos.KEYCODES.values())), len(macos.KEYCODES))

    def test_press_posts_down_and_up_and_needs_accessibility(self):
        q = fake_quartz([])
        with mock.patch.dict(sys.modules, {"Quartz": q}), mock.patch.object(macos, "accessibility_ok",
                                                                            lambda: True):
            macos.press([0x5B, 0x20])
            macos.lock()
        self.assertEqual(q.posted, [{"code": 49, "down": True, "flags": 0x100000},
                                    {"code": 49, "down": False, "flags": 0x100000},
                                    {"code": 12, "down": True, "flags": 0x140000},
                                    {"code": 12, "down": False, "flags": 0x140000}])
        q.posted.clear()
        with mock.patch.dict(sys.modules, {"Quartz": q}), mock.patch.object(macos, "accessibility_ok",
                                                                            lambda: False):
            with self.assertRaises(OSError):
                macos.press([0x5B, 0x20])
        self.assertEqual(q.posted, [])

    def test_open_url_app_and_settings_run_no_shell_and_use_fixed_arguments(self):
        with mock.patch.object(macos.subprocess, "Popen") as po:
            macos.open_url("https://example.org/a b".replace(" ", "%20"))
            macos.open_app("/Applications/Safari.app")
            macos.open_accessibility_settings()
        calls = [(c.args[0], c.kwargs) for c in po.call_args_list]
        self.assertEqual([c[0] for c in calls], [
            ["open", "--", "https://example.org/a%20b"], ["open", "-a", "/Applications/Safari.app"],
            ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"]])
        self.assertTrue(all(c[1].get("shell") is False for c in calls))

    def test_apps_are_found_by_name(self):
        with mock.patch.object(macos.os, "listdir", lambda d: ["Safari.app", "x.txt", ".app"]
                               if d == "/Applications" else []):
            self.assertEqual(macos.apps().get("Safari"), "/Applications/Safari.app")


class WindowsClipboardPrivate(unittest.TestCase):
    """windows_pc.Win32Clipboard._private with the Win32 calls faked: which clipboard formats are on the item."""

    def make(self, formats, history_value=None):
        from statspad.platform import windows_pc
        ids = {"ExcludeClipboardContentFromMonitorProcessing": 101, "CanIncludeInClipboardHistory": 102}
        u = types.SimpleNamespace(RegisterClipboardFormatW=lambda n: ids[n],
                                  IsClipboardFormatAvailable=lambda f: f in formats,
                                  GetClipboardData=lambda f: 1)
        import ctypes
        buf = ctypes.c_uint32(history_value or 0)
        k = types.SimpleNamespace(GlobalLock=lambda h: ctypes.addressof(buf), GlobalUnlock=lambda h: 1)
        c = windows_pc.Win32Clipboard.__new__(windows_pc.Win32Clipboard)
        c.u, c.k = u, k
        return c

    def test_exclude_from_monitor_processing_marks_it_private(self):
        self.assertTrue(self.make({101})._private())

    def test_history_flag_zero_is_private_one_is_not(self):
        self.assertTrue(self.make({102}, 0)._private())
        self.assertFalse(self.make({102}, 1)._private())

    def test_a_plain_item_is_not(self):
        self.assertFalse(self.make(set())._private())


# ---------- per-OS example buttons ----------
class Templates(unittest.TestCase):
    def test_each_os_gets_its_own_set(self):
        mac = [t["id"] for t in onboard.templates_for("darwin")]
        self.assertEqual(mac, ["prev", "play_pause", "next", "vol_down", "vol_up", "mute", "lock", "screenshot",
                               "spotlight", "mission"])
        win = [t["id"] for t in onboard.templates_for("win32")]
        for i in ("prev", "mute", "lock", "taskmgr", "snip", "desktop"):
            self.assertIn(i, win)
        self.assertEqual([t["id"] for t in onboard.templates_for("linux")], mac[:6])
        self.assertEqual(onboard.TEMPLATES, onboard.templates_for(sys.platform))

    def test_mac_buttons_are_mac_only_and_load_there(self):
        cfg = {"actions": [dict(t) for t in onboard.templates_for("darwin")]}
        for host, n in (("mac", 10), ("win", 0), ("linux", 0)):
            with as_host(host)[0]:
                self.assertEqual(len(server.load_actions(cfg)), n, host)
        for t in onboard.templates_for("darwin"):
            self.assertEqual(t["platform"], "mac")
        for t in onboard.templates_for("linux"):
            self.assertEqual(t["platform"], "any")
        self.assertFalse(any("win" in t.get("keys", "") for t in onboard.templates_for("darwin")))


# ---------- the editor's backend ----------
class Editor(Base):
    URL = "/setup/api/macros"

    async def finish(self):
        await self.c.post("/setup/api/finish", json={}, headers=H)

    def steps(self, *s):
        return list(s)

    async def test_before_setup_is_done_there_is_no_editor(self):
        for method, path in (("get", self.URL), ("post", self.URL), ("post", self.URL + "/test")):
            r = await getattr(self.c, method)(path, headers=H, **({"json": {}} if method == "post" else {}))
            self.assertEqual((r.status, (await r.json())["error"]), (403, "local_only"), path)

    async def test_an_admin_screen_gets_403_on_every_editor_route(self):
        await self.finish()
        from statspad import pairing
        key, sid = pair(self.app, ["view", "admin"])
        n = (await (await self.c.get("/setup/api/challenge", headers=LAN)).json())["n"]
        r = await self.c.post("/setup/api/signin", headers=dict(H, **LAN),
                              json={"sid": sid, "n": n, "mac": pairing.hmac_hex(key, "setup|" + n)})
        self.assertEqual(r.status, 200)
        self.assertEqual((await self.state(LAN))["session"], "admin")
        for method, path in (("get", self.URL), ("post", self.URL), ("post", self.URL + "/test"),
                             ("get", "/setup/api/accessibility"), ("post", "/setup/api/accessibility/open")):
            r = await getattr(self.c, method)(path, headers=dict(H, **LAN),
                                              **({"json": {"macros": []}} if method == "post" else {}))
            self.assertEqual((r.status, (await r.json())["error"]), (403, "local_only"), path)
        self.assertEqual(self.app["actions"].keys(), {"mine"} & self.app["actions"].keys())    # nothing changed

    async def test_this_pc_lists_saves_backs_up_and_keeps_old_entries_byte_for_byte(self):
        await self.finish()
        adm = {"X-Statspad-Admin": self.app["admin_key"]}
        host = macros.here()
        listing = await (await self.c.get(self.URL, headers=adm)).json()
        self.assertEqual([m["id"] for m in listing["macros"]], ["mine"])
        self.assertEqual((listing["macros"][0]["legacy"], listing["macros"][0]["risky"],
                          listing["macros"][0]["assistant"]), (True, True, host == "win"))   # a Win hotkey
        self.assertEqual(listing["limits"]["steps"], 10)
        new = {"id": "web", "label": "Docs", "group": "Web", "platform": host if host in ("win", "mac") else "any",
               "steps": [{"type": "url", "url": "https://example.org/docs"}, {"type": "wait", "ms": 100}]}
        body = {"macros": [{"id": "mine", "legacy": True, "assistant": True}, new]}
        before = (self.data / "config.json").read_bytes()
        r = await self.c.post(self.URL, json=body, headers=dict(H, **adm))
        self.assertEqual(r.status, 200, await r.text())
        cfg = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["actions"][0], {"id": "mine", "label": "My script", "type": "hotkey",
                                             "keys": "ctrl+alt+m"})                   # as it was
        self.assertEqual(json.dumps(cfg["actions"][0]), json.dumps(           # the same bytes, not only the same values
            {"id": "mine", "label": "My script", "type": "hotkey", "keys": "ctrl+alt+m"}))
        self.assertEqual(cfg["actions"][1]["steps"][0], {"type": "url", "url": "https://example.org/docs"})
        self.assertEqual(cfg["assistant"]["actions"], ["mine"])             # the new macro starts off for Statsy
        self.assertEqual((self.data / "config.json.bak-macros").read_bytes(), before)
        self.assertEqual(self.app["assistant"].allowed, ["mine"] if host == "win" else [])   # live: a Win hotkey
        if host in ("win", "mac"):
            self.assertIn("web", self.app["actions"])
        # a second save leaves the first backup alone
        await self.c.post(self.URL, json={"macros": [{"id": "mine", "legacy": True}]}, headers=dict(H, **adm))
        self.assertEqual((self.data / "config.json.bak-macros").read_bytes(), before)
        self.assertEqual(self.app["assistant"].allowed, [])

    async def test_untouched_old_entries_keep_their_source_text_even_with_a_repeated_id(self):
        await self.finish()
        adm = {"X-Statspad-Admin": self.app["admin_key"]}
        a_src = '{ "keys" :"ctrl+alt+m",   "label":"M\u00efne",\t"type":  "hotkey", "id":"mine", "extra":[1,  2.5,null,true] }'
        b_src = '{"zz": {"y":1,\n      "x" : 2}, "id": "mine", "platform":"mac", "type":"lock", "label":"Mac lock"}'
        a, b = json.loads(a_src), json.loads(b_src)
        cfg = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        text = json.dumps(dict(cfg, actions=["@A@", "@B@"]), indent=2).replace('"@A@"', a_src).replace('"@B@"', b_src)
        (self.data / "config.json").write_text(text, encoding="utf-8")
        self.app["cfg"]["actions"] = [json.loads(json.dumps(a)), json.loads(json.dumps(b))]
        body = {"macros": [{"id": "mine", "legacy": True, "platform": "mac"},
                           {"id": "mine", "legacy": True, "platform": "win"}]}
        r = await self.c.post(self.URL, json=body, headers=dict(H, **adm))
        self.assertEqual(r.status, 200, await r.text())
        new = (self.data / "config.json").read_text(encoding="utf-8")
        self.assertIn(a_src, new)                                      # the original text: odd spacing, \u escape
        self.assertIn(b_src, new)
        self.assertLess(new.index(b_src), new.index(a_src))            # in the order the owner sent them
        self.assertEqual(json.loads(new)["actions"], [b, a])
        # an older page sends no platform: the entries come back in the order they were sent, once each
        r = await self.c.post(self.URL, json={"macros": [{"id": "mine", "legacy": True}] * 2}, headers=dict(H, **adm))
        self.assertEqual(r.status, 200, await r.text())
        new = (self.data / "config.json").read_text(encoding="utf-8")
        self.assertIn(a_src, new)
        self.assertIn(b_src, new)
        self.assertLess(new.index(b_src), new.index(a_src))
        r = await self.c.post(self.URL, json={"macros": [{"id": "mine", "legacy": True}] * 3}, headers=dict(H, **adm))
        self.assertEqual(r.status, 400)                                             # there are only two

    async def test_an_old_any_entry_for_win_keys_shows_as_windows_only_and_is_rewritten_only_on_save(self):
        await self.finish()
        adm = {"X-Statspad-Admin": self.app["admin_key"]}
        src = '{"id":"lk",  "label":"L\u00f6ck", "type":"hotkey", "keys":"win+l",  "platform":"any"}'
        keep = '{ "id" : "k2", "type":"media",  "key":"next", "label":"N" }'
        cfg = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        text = json.dumps(dict(cfg, actions=["@A@", "@B@"]), indent=2).replace('"@A@"', src).replace('"@B@"', keep)
        (self.data / "config.json").write_text(text, encoding="utf-8")
        self.app["cfg"]["actions"] = [json.loads(src), json.loads(keep)]
        listing = await (await self.c.get(self.URL, headers=adm)).json()
        by = {m["id"]: m for m in listing["macros"]}
        self.assertEqual((by["lk"]["platform"], by["lk"]["here"]), ("win", macros.here() == "win"))
        self.assertEqual((self.data / "config.json").read_text(encoding="utf-8"), text)      # a listing writes nothing
        body = {"macros": [{"id": "lk", "legacy": True, "platform": "win"}, {"id": "k2", "legacy": True}]}
        r = await self.c.post(self.URL, json=body, headers=dict(H, **adm))
        self.assertEqual(r.status, 200, await r.text())
        new = (self.data / "config.json").read_text(encoding="utf-8")
        self.assertIn(src.replace('"any"', '"win"'), new)              # only the platform value changed
        self.assertIn(keep, new)                                       # the other entry: unchanged text
        self.assertEqual(json.loads(new)["actions"][0]["platform"], "win")

    async def put_config(self, src_a, src_b, nl):
        """config.json holding two old entries as exact source text, its own lines ended with `nl`; returns the bytes."""
        cfg = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        text = json.dumps(dict(cfg, actions=["@A@", "@B@"]), indent=2).replace("\n", nl)
        text = text.replace('"@A@"', src_a).replace('"@B@"', src_b)
        (self.data / "config.json").write_bytes(text.encode("utf-8"))
        self.app["cfg"]["actions"] = [json.loads(src_a), json.loads(src_b)]

    async def save_both(self):
        adm = dict(H, **{"X-Statspad-Admin": self.app["admin_key"]})
        r = await self.c.post(self.URL, json={"macros": [{"id": "a1", "legacy": True}, {"id": "b2", "legacy": True}]},
                              headers=adm)
        self.assertEqual(r.status, 200, await r.text())
        return (self.data / "config.json").read_bytes()

    async def test_a_save_keeps_the_files_line_endings_byte_for_byte(self):
        await self.finish()
        a = '{"id": "a1", "type": "media", "key": "next",\n   "label": "A"}'            # a bare LF inside an entry
        b = '{ "id":"b2", "type":"media", "key":"prev" }'
        for nl in ("\n", "\r\n"):
            await self.put_config(a, b, nl)
            new = await self.save_both()
            self.assertIn(a.encode(), new)                                      # the entry's own bytes, LF or not
            self.assertIn(b.encode(), new)
            if nl == "\n":
                self.assertNotIn(b"\r", new)                                    # an LF file stays LF
            else:
                self.assertEqual(new.count(b"\r\n"), new.count(b"\n") - 1)      # CRLF: all but the entry's own LF
                self.assertTrue(new.count(b"\r\n") > 5)
        # a second save changes nothing at all
        self.assertEqual(await self.save_both(), new)

    async def test_an_escaped_platform_key_is_migrated_in_place(self):
        await self.finish()
        a = '{"id":"a1", "type":"hotkey", "keys":"win+l", "platfor\u006d" :  "any"}'
        b = '{ "id":"b2", "type":"media", "key":"prev" }'
        await self.put_config(a, b, "\n")
        new = await self.save_both()
        self.assertIn(a.replace('"any"', '"win"').encode(), new)                # only the value changed
        self.assertIn(b.encode(), new)
        self.assertEqual(json.loads(new)["actions"][0]["platform"], "win")

    async def test_a_bad_macro_is_refused_and_nothing_is_written(self):
        await self.finish()
        adm = dict(H, **{"X-Statspad-Admin": self.app["admin_key"]})
        before = (self.data / "config.json").read_bytes()
        bad = [{"id": "x", "label": "X", "steps": [{"type": "url", "url": "file:///etc/passwd"}]},
               {"id": "x", "label": "X", "steps": [{"type": "launch", "app": "../../evil"}]},
               {"id": "bad id", "label": "X", "steps": [{"type": "lock"}]},
               {"id": "x", "label": "", "steps": [{"type": "lock"}]},
               {"id": "x", "label": "X", "steps": [{"type": "lock"}] * 11},
               {"id": "x", "label": "X", "platform": "amiga", "steps": [{"type": "lock"}]},
               {"id": "x", "label": "X", "type": "hotkey", "keys": "ctrl+a"},         # an old-style entry, not legacy:true
               {"id": "nope", "legacy": True}, "x"]
        for m in bad:
            r = await self.c.post(self.URL, json={"macros": [m]}, headers=adm)
            self.assertEqual(r.status, 400, m)
        dup = {"id": "d", "label": "D", "platform": "any", "steps": [{"type": "lock"}]}
        r = await self.c.post(self.URL, json={"macros": [dup, dup]}, headers=adm)
        self.assertEqual((r.status, (await r.json())["error"]), (400, "duplicate"))
        self.assertEqual((self.data / "config.json").read_bytes(), before)
        self.assertFalse((self.data / "config.json.bak-macros").exists())

    async def test_test_button_runs_one_macro_once_through_the_gate(self):
        await self.finish()
        adm = dict(H, **{"X-Statspad-Admin": self.app["admin_key"]})
        ran = []
        m = {"id": "t", "label": "T", "platform": "any", "steps": [{"type": "media", "key": "next"}]}
        with mock.patch.object(server, "press", ran.append):
            r = await self.c.post(self.URL + "/test", json={"macro": m}, headers=adm)
            self.assertEqual((r.status, await r.json()), (200, {"ok": True}))
            r = await self.c.post(self.URL + "/test", json={"id": "mine"}, headers=adm)      # an existing button
            self.assertEqual(r.status, 200 if macros.here() == "win" else 404)            # a Win hotkey: not on a Mac
        self.assertEqual(ran[0], [0xB0])
        other = dict(m, platform="mac" if macros.here() != "mac" else "win")
        r = await self.c.post(self.URL + "/test", json={"macro": other}, headers=adm)
        self.assertEqual((r.status, (await r.json())["error"]), (400, "other_os"))
        r = await self.c.post(self.URL + "/test", json={"id": "ghost"}, headers=adm)
        self.assertEqual(r.status, 404)

    async def test_accessibility_reports_only_on_a_mac_and_opens_a_fixed_pane(self):
        await self.finish()
        adm = dict(H, **{"X-Statspad-Admin": self.app["admin_key"]})
        r = await self.c.get("/setup/api/accessibility", headers=adm)
        if sys.platform != "darwin":
            self.assertEqual(await r.json(), {"mac": False, "ok": None, "titles": None})
            r = await self.c.post("/setup/api/accessibility/open", json={}, headers=adm)
            self.assertEqual(r.status, 400)
        with mock.patch.object(onboard.sys, "platform", "darwin"), \
                mock.patch.object(macos, "accessibility_ok", lambda: True):
            with mock.patch.object(macos, "screen_recording_ok", lambda: False):
                self.assertEqual(onboard.accessibility(), {"mac": True, "ok": True, "titles": False, "packaged": False})
        opened = []
        fake = types.SimpleNamespace(open_accessibility_settings=lambda: opened.append(1))
        with mock.patch.object(onboard.sys, "platform", "darwin"), \
                mock.patch.object(onboard.platform, "features", lambda *a: fake):
            r = await self.c.post("/setup/api/accessibility/open", json={}, headers=adm)
        self.assertEqual((r.status, opened), (200, [1]))

    async def test_the_guide_opens_only_the_two_fixed_panes(self):
        await self.finish()
        adm = dict(H, **{"X-Statspad-Admin": self.app["admin_key"]})
        opened = []
        fake = types.SimpleNamespace(open_accessibility_settings=lambda: opened.append("acc"),
                                     open_screen_recording_settings=lambda: opened.append("screen"))
        with mock.patch.object(onboard.sys, "platform", "darwin"),                 mock.patch.object(onboard.platform, "features", lambda *a: fake):
            for body, status in (({"pane": "screen"}, 200), ({"pane": "accessibility"}, 200), ({}, 200),
                                 ({"pane": "x-apple.systempreferences:evil"}, 400), ({"pane": 7}, 400)):
                r = await self.c.post("/setup/api/accessibility/open", json=body, headers=adm)
                self.assertEqual(r.status, status, body)
        self.assertEqual(opened, ["screen", "acc", "acc"])

    async def test_the_guide_routes_are_this_pcs_window_only_during_setup_too(self):
        adm = dict(H, **{"X-Statspad-Admin": self.app["admin_key"]})       # setup is not finished yet
        r = await self.c.get("/setup/api/accessibility", headers=adm)
        self.assertEqual(r.status, 200)
        r = await self.c.get("/setup/api/accessibility", headers=dict(H, **LAN))
        self.assertIn((r.status, (await r.json())["error"]), ((401, "locked"), (403, "local_only")))   # never reachable from the LAN

    async def test_listing_has_the_raw_table_of_an_old_entry_and_the_defaults(self):
        await self.finish()
        adm = {"X-Statspad-Admin": self.app["admin_key"]}
        listing = await (await self.c.get(self.URL, headers=adm)).json()
        mine = listing["macros"][0]
        self.assertEqual(set(mine["raw"]), {"type", "path", "args"})
        self.assertTrue(listing["defaults"])
        for d in listing["defaults"]:
            self.assertEqual(set(d), {"id", "label", "group", "icon", "platform", "steps"})
            self.assertTrue(d["steps"])
        launch = {"id": "pad", "label": "Pad", "type": "launch", "path": "/opt/x/a.exe", "args": ["-q"]}
        self.assertEqual(onboard.legacy_table(launch), {"type": "launch", "path": "/opt/x/a.exe", "args": "-q"})

    async def test_a_failed_test_says_which_step_and_why(self):
        await self.finish()
        adm = dict(H, **{"X-Statspad-Admin": self.app["admin_key"]})
        m = {"id": "t", "label": "T", "platform": "any",
             "steps": [{"type": "wait", "ms": 10}, {"type": "launch", "app": "Nope Not Installed"}]}
        r = await self.c.post(self.URL + "/test", json={"macro": m}, headers=adm)
        j = await r.json()
        self.assertEqual((r.status, j["error"], j["step"]), (500, "run_failed", 1), j)
        self.assertIn(j["reason"], ("app_missing", "failed"))


class Assistant(unittest.TestCase):
    def test_cli_lookup_also_tries_the_places_a_mac_installs_to(self):
        from statspad import assistant
        with mock.patch.object(assistant.shutil, "which", lambda n: None), \
                mock.patch.object(assistant.sys, "platform", "darwin"), \
                mock.patch.object(assistant.os, "access", lambda p, m: True), \
                mock.patch.object(Path, "is_file", lambda self: str(self).replace("\\", "/").endswith(
                    "/opt/homebrew/bin/claude")):
            self.assertTrue(assistant._which("claude").replace("\\", "/").endswith("/opt/homebrew/bin/claude"))
            self.assertIsNone(assistant._which("codex"))

    def test_codex_lookup_without_a_localappdata_folder_looks_nowhere_relative(self):
        from statspad import assistant
        with mock.patch.dict(assistant.os.environ, {}, clear=False) as env:
            env.pop("LOCALAPPDATA", None)
            with mock.patch.object(assistant, "_which", lambda *n: None):
                self.assertIsNone(assistant.find_codex())


class Clock:
    """macros.time stand-in: sleeping only moves the clock, nothing really waits."""

    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s


class RunnerRules(unittest.TestCase):
    """P4 fix round: the run itself keeps the budget, the Win-key rule and the Accessibility reason."""

    def setUp(self):
        self.pressed, self.clock = [], Clock()
        for p in [mock.patch.object(macros, "time", self.clock), mock.patch.object(server, "press", self.pressed.append),
                  mock.patch.object(server, "LOCK", lambda: None)]:
            p.start()
            self.addCleanup(p.stop)

    def run_macro(self, host, steps, plat="any", **extra):
        with as_host(host)[0]:
            acts = server.load_actions({"actions": [dict({"id": "m", "platform": plat, "steps": steps}, **extra)]})
            return server.do_action(acts, {"action": "m"}, "s1")

    def test_an_old_any_entry_with_one_systems_keys_belongs_to_that_system(self):
        win_l = {"id": "lk", "type": "hotkey", "keys": "Win+L", "platform": "any"}
        win_e = {"id": "we", "type": "hotkey", "keys": "win+e", "platform": "any"}
        cmd_q = {"id": "cq", "type": "hotkey", "keys": "cmd+q", "platform": "any"}
        copy = {"id": "cp", "type": "hotkey", "keys": "ctrl+c", "platform": "any"}
        self.assertEqual([macros.entry_platform(x) for x in (win_l, win_e, cmd_q, copy)], ["win", "win", "mac", "any"])
        locks = []
        with mock.patch.object(server, "LOCK", lambda: locks.append(1)):
            with as_host("mac")[0]:
                acts = server.load_actions({"actions": [win_l, win_e, cmd_q, copy]})
                self.assertEqual(sorted(acts), ["cp", "cq"])                    # a Mac never shows or runs the Win ones
                self.assertEqual(server.do_action(acts, {"action": "lk"}, "s1"), (False, "unknown action"))
            self.assertEqual(locks, [])                                        # Mac Lock never fires from Win+L
            with as_host("win")[0]:
                self.assertEqual(sorted(server.load_actions({"actions": [win_l, win_e, cmd_q, copy]})), ["cp", "lk", "we"])
        self.assertEqual(win_l["platform"], "any")                             # the entry itself is not changed

    def test_two_five_second_waits_then_keys_never_press_the_keys(self):
        keys = {"type": "keys", "keys": "ctrl+a"}
        w5 = {"type": "wait", "ms": 5000}
        self.assertEqual(self.run_macro("win", [w5, w5, keys]), (False, "budget"))
        self.assertEqual(self.pressed, [])
        self.assertEqual(self.clock.t, 10.0)                                     # it waited, then stopped
        self.assertEqual(self.run_macro("win", [w5, {"type": "wait", "ms": 4000}, keys]), (True, None))
        self.assertEqual(len(self.pressed), 1)
        self.assertEqual(self.run_macro("win", [w5, w5]), (True, None))          # exactly 10 s of waiting is fine

    def test_a_slow_step_counts_towards_the_ten_seconds(self):
        clock, calls = self.clock, []

        def slow_press(vks):
            clock.t += 3.0                                   # a media step that takes 3 s of its own
            calls.append(vks)
        ops = types.SimpleNamespace(lock=lambda: calls.append("lock"), parse_combo=server.parse_combo,
                                    press=slow_press, MEDIA={"next": 0xB0}, VOLUME={})
        w5, w4 = {"type": "wait", "ms": 5000}, {"type": "wait", "ms": 4000}
        steps = [w5, w4, {"type": "media", "key": "next"}, {"type": "lock"}]
        with self.assertRaises(macros.Stopped) as c:         # 9 s of waits + 3 s step = 12 s: never a success
            macros.make_run(steps, ops)()
        self.assertEqual((c.exception.reason, c.exception.step), ("budget", 2))
        self.assertEqual(len([x for x in calls if x == "lock"]), 0)          # no step after the slow one
        self.assertEqual(clock.t, 12.0)
        clock.t = 0.0
        macros.make_run([w5, {"type": "media", "key": "next"}], ops)()       # 8 s in all is fine
        self.assertEqual(clock.t, 8.0)

    def test_a_wait_sleeps_at_most_the_time_left_after_a_slow_step(self):
        clock = self.clock
        ops = types.SimpleNamespace(lock=lambda: None, parse_combo=server.parse_combo,
                                    press=lambda vks: setattr(clock, "t", clock.t + 7.0), MEDIA={}, VOLUME={})
        steps = [{"type": "keys", "keys": "ctrl+a"}, {"type": "wait", "ms": 6000}, {"type": "lock"}]
        with self.assertRaises(macros.Stopped) as c:
            macros.make_run(steps, ops)()
        self.assertEqual((c.exception.reason, c.exception.step, clock.t), ("budget", 1, 10.0))

    def test_a_step_that_waits_on_a_program_is_given_the_time_left_as_its_timeout(self):
        seen = []
        run = lambda cmd, **kw: (seen.append(kw["timeout"]), types.SimpleNamespace(returncode=0, stdout="x", stderr=""))[1]
        with mock.patch.object(macos, "RUN", run):
            macos.osascript("return 1")
            macros.platform.BUDGET.left = lambda: 2.5
            try:
                macos.osascript("return 1")
            finally:
                macros.platform.BUDGET.left = None
        self.assertEqual(seen, [macos.TIMEOUT, 2.5])

    def test_no_player_probe_or_osascript_starts_after_the_ten_seconds(self):
        clock, log = self.clock, []

        def run(cmd, **kw):
            log.append((cmd[0], kw["timeout"]))
            clock.t += 0.75                                   # every probe takes 0.75 s
            return types.SimpleNamespace(returncode=0 if cmd[-1] == "Music" else 1, stdout="", stderr="")
        ops = types.SimpleNamespace(MEDIA={"next": 0xB0}, VOLUME={}, press=lambda vks: macos.media_key("next"),
                                    lock=lambda: None, parse_combo=server.parse_combo)
        steps = [{"type": "wait", "ms": 5000}, {"type": "wait", "ms": 4000}, {"type": "media", "key": "next"}]
        with mock.patch.object(macos, "RUN", run), self.assertRaises(macros.Stopped) as c:
            macros.make_run(steps, ops)()
        self.assertEqual(c.exception.reason, "budget")
        # the probes were each held to the time left (1.0 s, then 0.25 s); no osascript was ever started
        self.assertEqual(log, [("pgrep", 1.0), ("pgrep", 0.25)])
        self.assertLessEqual(clock.t, 10.5)

    def test_a_config_that_got_past_the_cleaning_is_still_stopped_by_the_runner(self):
        run = macros.make_run
        calls = []
        ops = types.SimpleNamespace(lock=lambda: calls.append("lock"), parse_combo=server.parse_combo,
                                    press=self.pressed.append)
        with self.assertRaises(macros.Stopped) as c:
            run([{"type": "lock"}] * 11, ops)()                                  # 11 steps
        self.assertEqual((c.exception.reason, calls), ("budget", []))
        with self.assertRaises(macros.Stopped) as c:
            run([{"type": "wait", "ms": 6000}, {"type": "wait", "ms": 6000}, {"type": "lock"}], ops)()
        self.assertEqual((c.exception.reason, c.exception.step, self.clock.t), ("budget", 1, 10.0))
        fake = Fake()
        with as_host("mac", fake)[1], self.assertRaises(macros.Stopped) as c:
            run([{"type": "text", "text": "a" * 501}], ops)()                    # 500 characters in a step
        self.assertEqual((c.exception.reason, fake.calls), ("budget", []))
        self.assertEqual(calls, [])

    def test_a_win_chord_in_a_macro_for_any_os_is_skipped_on_a_mac_with_no_ctrl_to_cmd(self):
        steps = [{"type": "keys", "keys": "win+d"}, {"type": "media", "key": "next"}]
        self.assertEqual(self.run_macro("mac", steps), (False, "not for this OS"))
        self.assertEqual(self.pressed, [[0xB0]])                                  # the media step ran, no Cmd+D, no Ctrl+D
        del self.pressed[:]
        self.assertEqual(self.run_macro("win", steps), (True, None))
        self.assertEqual([p[0] for p in self.pressed], [0x5B, 0xB0])              # Windows: unchanged
        del self.pressed[:]
        # an older entry for any OS is read as a Windows one: a Mac doesn't even list it
        old = {"id": "m", "platform": "any", "type": "hotkey", "keys": "win+shift+s"}
        with as_host("mac")[0]:
            self.assertEqual(server.do_action(server.load_actions({"actions": [old]}), {"action": "m"}),
                             (False, "unknown action"))
        self.assertEqual(self.pressed, [])
        self.assertEqual(self.run_macro("mac", [{"type": "keys", "keys": "cmd+space"}], plat="mac"), (True, None))
        self.assertEqual(self.pressed, [[0x5B, 0x20]])

    def test_a_missing_accessibility_permission_is_its_own_reason_for_run_and_remote(self):
        err = OSError(macos.ACCESSIBILITY)
        with mock.patch.object(server, "press", side_effect=err):
            self.assertEqual(self.run_macro("mac", [{"type": "keys", "keys": "ctrl+a"}]), (False, "accessibility"))
        fake = Fake()
        fake.input_why = macos.ACCESSIBILITY
        with as_host("mac", fake)[1]:
            self.assertEqual(self.run_macro("mac", [{"type": "text", "text": "hi"}]), (False, "accessibility"))
            self.assertEqual(self.run_macro("mac", [{"type": "launch", "app": "Nope"}]), (False, "action failed"))
        sent = []

        class Ws:
            async def send_json(self, m):
                sent.append(m)

        class Remote:
            def turn_on(self, ws, minutes):
                raise PermissionError(macos.ACCESSIBILITY)

            def state(self):
                return {}

        async def go():
            app = {"remote": Remote(), "settings": types.SimpleNamespace(get=lambda *a: 5)}
            with mock.patch.object(server, "publish", mock.AsyncMock()):
                await server.handle_remote(app, Ws(), {"type": "remote", "op": "on"})
        import asyncio
        asyncio.run(go())
        self.assertEqual(sent, [{"type": "result", "action": "remote", "ok": False, "error": "accessibility"}])

    def test_the_screen_page_shows_how_to_allow_it(self):
        page = (Path(server.__file__).parent.parent / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("m.error === 'accessibility'", page)
        self.assertIn("System Settings", page)
        self.assertIn("Privacy & Security", page)


class FreshConfig(unittest.TestCase):
    def test_no_risky_macro_starts_on_for_statsy(self):
        for plat in ("win32", "darwin", "linux"):
            cfg = json.loads(server.fresh_config_text(plat))
            by_id = {a["id"]: a for a in cfg["actions"]}
            on = cfg["assistant"]["actions"]
            self.assertTrue(on, plat)
            self.assertEqual([i for i in on if macros.risky(by_id[i])], [], plat)

    def test_a_fresh_config_has_the_buttons_of_its_own_os(self):
        example = server.paths.EXAMPLE_CONFIG.read_text(encoding="utf-8")
        self.assertEqual(server.fresh_config_text("win32"), example)              # Windows: the bundled example as it is
        for plat, host, n in (("darwin", "mac", 10), ("linux", "linux", 6)):
            cfg = json.loads(server.fresh_config_text(plat))
            ids = [a["id"] for a in cfg["actions"]]
            self.assertEqual(ids, [t["id"] for t in onboard.templates_for(plat)])
            self.assertTrue(set(cfg["assistant"]["actions"]) <= set(ids))
            with as_host(host)[0]:
                self.assertEqual(len(server.load_actions(cfg)), n, plat)           # never zero
        with as_host("win")[0]:
            self.assertEqual(len(server.load_actions(json.loads(example))), 12)

    def test_only_a_missing_config_is_created_an_existing_one_stays_as_it_is(self):
        import tempfile
        real = server.fresh_config_text
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            with mock.patch.object(server.paths, "config_path", lambda: p),                     mock.patch.object(server, "fresh_config_text", lambda plat=None: real("darwin")):
                with redirect_stdout(io.StringIO()):
                    cfg = server.load_config()
                self.assertEqual(len(cfg["actions"]), 10)
                self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["actions"][-1]["id"], "mission")
                p.write_text('{"actions": [], "port": 8791}', encoding="utf-8")
                before = p.read_bytes()
                server.load_config()
                self.assertEqual(p.read_bytes(), before)


V090_EXAMPLE = {"actions": [      # statspad/config.example.json as 0.9.0 wrote it on every OS, Macs included
    {"id": "prev", "label": "Previous", "group": "Media", "icon": "prev", "type": "media", "key": "prev"},
    {"id": "play_pause", "label": "Play / Pause", "group": "Media", "icon": "play", "type": "media", "key": "play_pause"},
    {"id": "next", "label": "Next", "group": "Media", "icon": "next", "type": "media", "key": "next"},
    {"id": "vol_down", "label": "Volume Down", "group": "Media", "icon": "vol_down", "type": "volume", "key": "down"},
    {"id": "vol_up", "label": "Volume Up", "group": "Media", "icon": "vol_up", "type": "volume", "key": "up"},
    {"id": "mute", "label": "Mute", "group": "Media", "icon": "mute", "type": "volume", "key": "mute"},
    {"id": "notepad", "label": "Notepad", "group": "Apps", "icon": "app", "type": "launch", "path": "notepad.exe", "args": []},
    {"id": "explorer", "label": "Explorer", "group": "Apps", "icon": "folder", "type": "launch", "path": "explorer.exe", "args": []},
    {"id": "terminal", "label": "Terminal", "group": "Apps", "icon": "terminal", "type": "launch", "path": "wt.exe", "args": []},
    {"id": "taskmgr", "label": "Task Manager", "group": "Shortcuts", "icon": "activity", "type": "hotkey", "keys": "ctrl+shift+esc"},
    {"id": "snip", "label": "Screenshot", "group": "Shortcuts", "icon": "screenshot", "type": "hotkey", "keys": "win+shift+s"},
    {"id": "lock", "label": "Lock PC", "group": "Shortcuts", "icon": "lock", "type": "lock"}],
    "assistant": {"enabled": True, "actions": ["prev", "play_pause", "next", "vol_down", "vol_up", "mute",
                                              "notepad", "explorer", "taskmgr", "lock"]}}


class UpdateFrom090(unittest.TestCase):
    """0.9.1 CI on macOS: a 0.9.0 config read every entry as Windows-only, so a Mac got no buttons and stopped at start
    on assistant.actions. An updated Mac must start, keep media, volume and Lock, and offer Statsy only what runs here."""

    def make(self, host):
        import tempfile
        from tests.test_setup import MemSecrets
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        cfg = json.loads(json.dumps(V090_EXAMPLE))
        (Path(d.name) / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        with as_host(host)[0]:
            return server.make_app(cfg, Path(d.name), secret_store=MemSecrets(Path(d.name)))

    def test_a_090_config_on_a_mac_starts_with_its_media_volume_and_lock(self):
        app = self.make("mac")
        self.assertEqual(list(app["actions"]), ["prev", "play_pause", "next", "vol_down", "vol_up", "mute", "lock"])
        self.assertEqual(app["assistant"].allowed, ["prev", "play_pause", "next", "vol_down", "vol_up", "mute", "lock"])

    def test_the_same_config_on_windows_keeps_every_button(self):
        app = self.make("win")
        self.assertEqual(len(app["actions"]), 12)
        self.assertEqual(app["assistant"].allowed, V090_EXAMPLE["assistant"]["actions"])

    def test_an_id_that_is_in_no_entry_still_stops_the_start(self):
        cfg = json.loads(json.dumps(V090_EXAMPLE))
        cfg["assistant"]["actions"].append("typo")
        import tempfile
        from tests.test_setup import MemSecrets
        with tempfile.TemporaryDirectory() as d, as_host("mac")[0]:
            with self.assertRaises(SystemExit):
                server.make_app(cfg, Path(d), secret_store=MemSecrets(Path(d)))

    def test_an_older_media_volume_or_lock_entry_is_for_any_os_and_a_marked_one_keeps_its_os(self):
        for a in V090_EXAMPLE["actions"]:
            want = "any" if a["type"] in ("media", "volume", "lock") else "win"
            self.assertEqual(macros.entry_platform(a), want, a["id"])
        self.assertEqual(macros.entry_platform({"id": "m", "type": "media", "key": "next", "platform": "win"}), "win")


class SetupSaveOfButtons(Base):
    """P4 fix round: the older setup save path (/setup/api/save {"macros": [...]})."""

    async def finish(self):
        await self.c.post("/setup/api/finish", json={}, headers=H)

    async def test_an_admin_screen_cannot_change_the_buttons_through_save(self):
        await self.finish()
        from statspad import pairing
        key, sid = pair(self.app, ["view", "admin"])
        n = (await (await self.c.get("/setup/api/challenge", headers=LAN)).json())["n"]
        r = await self.c.post("/setup/api/signin", headers=dict(H, **LAN),
                              json={"sid": sid, "n": n, "mac": pairing.hmac_hex(key, "setup|" + n)})
        self.assertEqual(r.status, 200)
        before, had = (self.data / "config.json").read_bytes(), set(self.app["actions"])
        for ids in ([], ["mute"]):
            r = await self.c.post("/setup/api/save", json={"macros": ids}, headers=dict(H, **LAN))
            self.assertEqual((r.status, (await r.json())["error"]), (403, "local_only"), ids)
        self.assertEqual((self.data / "config.json").read_bytes(), before)
        self.assertEqual(set(self.app["actions"]), had)

    def test_picking_templates_keeps_edited_template_buttons_and_hand_written_ones(self):
        import tempfile
        by_id = {t["id"]: t for t in onboard.TEMPLATES}
        edited = {"id": "lock", "label": "Lock it", "group": "Mine", "platform": "any", "steps": [{"type": "lock"}]}
        cfg = {"actions": [dict(by_id["mute"]), dict(edited), {"id": "mine", "type": "lock"}],
               "assistant": {"actions": ["mute", "lock", "mine"]}}
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            new = onboard.write_actions(p, cfg, {"play_pause", "lock"})
            self.assertEqual([a["id"] for a in new["actions"]], ["play_pause", "lock", "mine"])
            self.assertEqual(json.dumps(new["actions"][1]), json.dumps(edited))     # not replaced by the stock Lock
            self.assertEqual(new["assistant"]["actions"], ["lock", "mine"])          # mute is gone, so it leaves the list
            self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["actions"], new["actions"])
            new = onboard.write_actions(p, new, set())                               # nothing picked: stock ones go
            self.assertEqual([a["id"] for a in new["actions"]], ["lock", "mine"])    # the edited one stays


if __name__ == "__main__":
    unittest.main()
