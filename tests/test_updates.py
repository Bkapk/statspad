# SPDX-License-Identifier: AGPL-3.0-or-later
"""Updates (statspad/updates.py): the server shows the tray app's update state and relays a person's Check now and
install over the loopback link (statspad/shell.py). It never checks or installs by itself. The tray app is
faked here by a real HTTP listener on 127.0.0.1 that checks the token like the real one
(desktop/src-tauri/src/link.rs). No network, no installer runs.
Run: .venv\\Scripts\\python -m unittest -v tests.test_updates"""
import asyncio
import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from statspad import __version__, modules, onboard, server, shell, updates
from tests.test_setup import Base

TOKEN = "ab" * 32


class FakeTray:
    """The tray app's link: answers[path] = (status, body). Records (method, path, body) of each authorised call;
    a request without the right token gets 403 like the real link."""

    def __init__(self):
        self.answers = {"/update/check": (200, {"version": "9.0.0", "newer": True}),
                        "/update/install": (200, {"version": "9.0.0"}),
                        "/hello": (200, {"ok": True}),
                        "/update/state": (200, {"current": __version__, "auto": True, "automatic": True,
                                                "ready": None, "last_check": None, "last_error": None})}
        self.asked, self.refused = [], 0
        tray = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, method):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                if self.headers.get(shell.HEADER) != TOKEN:
                    tray.refused += 1
                    status, out = 403, {"error": "forbidden", "kind": "rejected"}
                else:
                    tray.asked.append((method, self.path, json.loads(body) if body else None))
                    status, out = tray.answers.get(self.path, (404, {"error": "not found", "kind": "rejected"}))
                data = out if isinstance(out, bytes) else json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.answer("GET")

            def do_POST(self):
                self.answer("POST")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def env(self, token=TOKEN):
        return mock.patch.dict(os.environ, {"STATSPAD_SHELL_URL": self.url, "STATSPAD_SHELL_TOKEN": token})


def no_tray():
    env = {k: v for k, v in os.environ.items() if k not in ("STATSPAD_SHELL_URL", "STATSPAD_SHELL_TOKEN")}
    return mock.patch.dict(os.environ, env, clear=True)


class Versions(unittest.TestCase):
    def test_order(self):
        k = updates.version_key
        self.assertLess(k("0.1.0.dev0"), k("0.1.0"))
        self.assertLess(k("0.1.0"), k("0.1.1"))
        self.assertLess(k("0.9.9"), k("0.10.0"))
        for bad in ("", "1.0", "v1.0.0", "1.0.0-rc1", "1.0.0.post1", None, "01.0.0x",
                    "0.9.0-dev3", "0.9.0-dev.", "0.9.0.dev-3", "0.9.0-dev.3.dev4", "0.9.0-beta.1", "0.9.0-dev.1234567"):
            self.assertIsNone(k(bad), bad)

    def test_dev_builds_sort_before_their_release(self):
        # the dev installer's label (packaging/build.ps1 -Dev) and the tray's semver agree on the order
        k = updates.version_key
        order = ["0.9.0-dev.2", "0.9.0-dev.3", "0.9.0-dev.10", "0.9.0", "0.9.1-dev.1", "0.9.1"]
        for a, b in zip(order, order[1:]):
            self.assertLess(k(a), k(b), (a, b))
        self.assertEqual(k("0.9.0.dev3"), k("0.9.0-dev.3"), "the source tree's PEP 440 spelling is the same build")
        self.assertIsNone(updates.RELEASE.match("0.9.0-dev.3"), "a dev build is never offered as a release")


class Relay(unittest.TestCase):
    """check() and install(): the tray app's answers, and every way they can fail."""

    def setUp(self):
        self.tray = FakeTray()
        self.addCleanup(self.tray.close)
        p = self.tray.env()
        p.start()
        self.addCleanup(p.stop)

    def test_check_relays_the_updaters_answer(self):
        r = updates.check()
        self.assertEqual(r, {"version": "9.0.0", "newer": True,
                             "notes": "https://github.com/Bkapk/statspad/releases/tag/v9.0.0", "state": None})
        self.assertEqual(self.tray.asked, [("GET", "/update/check", None)])

    def test_no_release_and_no_network_are_answers_not_failures(self):
        for state in ("none", "offline"):
            self.tray.answers["/update/check"] = (200, {"version": __version__, "newer": False, "state": state})
            with self.subTest(state=state):
                r = updates.check()
                self.assertEqual((r["state"], r["newer"]), (state, False))
        self.tray.answers["/update/check"] = (200, {"version": __version__, "newer": False, "state": "<x>"})
        self.assertIsNone(updates.check()["state"], "an unknown state is no state")

    def test_newer_needs_a_higher_version_too(self):
        with mock.patch.object(updates, "__version__", "9.0.0"):
            self.assertFalse(updates.check()["newer"], "the tray app can't make the same version 'newer'")
        self.tray.answers["/update/check"] = (200, {"version": "0.0.1", "newer": True})
        self.assertFalse(updates.check()["newer"], "nor an older one")
        self.tray.answers["/update/check"] = (200, {"version": "9.0.0", "newer": False})
        self.assertFalse(updates.check()["newer"])

    def test_a_bad_answer_is_rejected(self):
        for body in ({"version": "9.0.0 "}, {"version": "javascript:x"}, {"newer": True}, ["9.0.0"], b"not json"):
            self.tray.answers["/update/check"] = (200, body)
            with self.subTest(body=body), self.assertRaises(updates.Rejected):
                updates.check()

    def test_the_updaters_failures_keep_their_kind(self):
        for kind, exc in (("offline", updates.Offline), ("none", updates.NoRelease), ("rejected", updates.Rejected)):
            self.tray.answers["/update/check"] = (502, {"error": "signature didn't verify", "kind": kind})
            with self.subTest(kind=kind), self.assertRaisesRegex(exc, "signature"):
                updates.check()
        self.tray.answers["/update/check"] = (500, b"<html>")            # no JSON: still a refusal, never trusted
        with self.assertRaisesRegex(updates.Rejected, "HTTP 500"):
            updates.check()

    def test_install_returns_the_version_or_says_why_not(self):
        self.assertEqual(updates.install(), "9.0.0")
        self.assertEqual(self.tray.asked[-1], ("POST", "/update/install", {}))
        self.tray.answers["/update/install"] = (409, {"error": "nothing newer", "kind": "current"})
        with self.assertRaisesRegex(RuntimeError, "already the newest"):
            updates.install()
        self.tray.answers["/update/install"] = (409, {"error": "busy", "kind": "busy"})
        with self.assertRaisesRegex(RuntimeError, "already running"):
            updates.install()
        self.tray.answers["/update/install"] = (502, {"error": "signature didn't verify", "kind": "rejected"})
        with self.assertRaisesRegex(updates.Rejected, "signature"):
            updates.install()
        self.tray.answers["/update/install"] = (200, {"version": "../x"})
        with self.assertRaises(updates.Rejected):
            updates.install()

    def test_the_switch_is_relayed_as_a_strict_bool(self):
        self.tray.answers["/update/auto"] = (200, {"auto": False})
        self.assertIs(updates.set_auto(False), False)
        self.assertEqual(self.tray.asked, [("POST", "/update/auto", {"auto": False})])
        for bad in (0, 1, "false", None, [], {"auto": False}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                updates.set_auto(bad)
        self.assertEqual(len(self.tray.asked), 1, "nothing odd reaches the tray")
        self.tray.answers["/update/auto"] = (500, {"error": "couldn't save the choice: C:\\Users\\x", "kind": "not_saved"})
        with self.assertRaises(updates.UpdateError) as e:
            updates.set_auto(True)
        self.assertEqual((e.exception.kind, e.exception.text()), ("not_saved", updates.ERRORS["not_saved"]))
        for body in ({"auto": "yes"}, {}, ["auto"]):
            self.tray.answers["/update/auto"] = (200, body)
            with self.subTest(body=body), self.assertRaises(updates.Rejected):
                updates.set_auto(True)
        with no_tray(), self.assertRaises(updates.FromSource):
            updates.set_auto(True)

    def test_a_wrong_token_is_refused_by_the_tray(self):
        with self.tray.env(token="cd" * 32), self.assertRaises(updates.Rejected):
            updates.check()
        self.assertEqual((self.tray.asked, self.tray.refused), ([], 1))

    def test_a_tray_that_doesnt_answer_is_offline(self):
        self.tray.close()
        with self.assertRaisesRegex(updates.Offline, "didn't answer"):
            updates.check()

    def test_from_source_nothing_is_asked(self):
        with no_tray():
            self.assertFalse(updates.installed())
            with self.assertRaises(updates.FromSource):
                updates.check()
            with self.assertRaisesRegex(RuntimeError, "git pull"):
                updates.install()
        self.assertEqual(self.tray.asked, [])


class State(unittest.TestCase):
    """What the tray reports (GET /update/state) is checked field by field, and screens get fixed texts only."""

    def setUp(self):
        self.tray = FakeTray()
        self.addCleanup(self.tray.close)
        p = self.tray.env()
        p.start()
        self.addCleanup(p.stop)

    def test_the_trays_state_is_read_and_odd_values_are_dropped(self):
        self.tray.answers["/update/state"] = (200, {"current": __version__, "auto": True, "automatic": True,
                                                    "ready": "99.0.0", "last_check": 1765000000, "last_error": None})
        self.assertEqual(updates.state(), {"auto": True, "automatic": True, "ready": "99.0.0",
                                           "last_check": 1765000000, "seq": None, "session": None, "error_kind": None})
        self.assertEqual(self.tray.asked, [("GET", "/update/state", None)], "one loopback read, nothing else")
        for bad in ("javascript:alert(1)", "0.0.1", __version__, "99.0.0-dev.1", 99, None):
            self.tray.answers["/update/state"] = (200, {"ready": bad, "auto": "yes", "last_check": "x"})
            st = updates.state()
            self.assertEqual((st["ready"], st["auto"], st["last_check"]), (None, None, None), bad)
        self.tray.answers["/update/state"] = (200, ["x"])
        with self.assertRaises(updates.Rejected):
            updates.state()

    def test_a_screen_sees_a_fixed_text_never_the_trays_message(self):
        secret = "error sending request for url (C:\\Users\\someone\\AppData\\Local\\Temp\\x.exe)"
        self.tray.answers["/update/state"] = (200, {"auto": True, "automatic": True, "ready": None,
                                                    "last_check": 1765000000,
                                                    "last_error": {"kind": "offline", "msg": secret}})
        u = updates.Updates(None)
        u.take_state(updates.state())
        v = u.view()
        self.assertEqual((v["error"], v["note"], v["note_kind"]), (None, updates.ERRORS["offline"], "offline"))
        self.assertNotIn("Users", json.dumps(v))
        self.tray.answers["/update/state"] = (200, {"last_error": {"kind": "<script>", "msg": secret}})
        u.take_state(updates.state())
        self.assertEqual(u.view()["error"], updates.ERRORS["rejected"], "an unknown kind: the generic text")

    def test_a_stale_calm_failure_never_hides_the_trays_real_error(self):
        # Shield's case: a relay check found no release at t=1000; the tray then reports a rejected signature at 2000
        u = updates.Updates(None)
        u.note_fail(updates.NoRelease(), 1000)
        u.take_state({"ready": None, "last_check": 2000, "error_kind": "rejected"})
        self.assertEqual(u.error, updates.ERRORS["rejected"])
        self.assertIsNone(u.note)
        # the other order: the tray's real error first, a calm failure after, then the tray reports again
        u = updates.Updates(None)
        u.take_state({"ready": None, "last_check": 1000, "error_kind": "rejected"})
        u.note_fail(updates.NoRelease(), 1500)
        u.take_state({"ready": None, "last_check": 1000, "error_kind": "rejected"})   # the older tray state again
        self.assertEqual(u.error, updates.ERRORS["rejected"], "a calm failure never overrides a real tray error")
        self.assertIsNone(u.note)
        u.take_state({"ready": None, "last_check": 2000, "error_kind": "none"})
        self.assertIsNone(u.error)
        self.assertEqual(u.note, updates.ERRORS["none"])

    def test_a_failure_the_tray_recorded_in_the_same_second_as_a_check_stays(self):
        # the tray numbers its records: a manual install's safety error comes after the feed check of the same second
        u = updates.Updates(None)
        u.take_state({"ready": None, "last_check": 1000, "seq": 1, "error_kind": None})   # the feed check
        u.take_state({"ready": None, "last_check": 1000, "seq": 2, "error_kind": "rejected"})   # then the bad signature
        self.assertEqual(u.error, updates.ERRORS["rejected"])
        u.take_state({"ready": None, "last_check": 1000, "seq": 2, "error_kind": "rejected"})   # polling again
        self.assertEqual(u.error, updates.ERRORS["rejected"], "polling doesn't erase it")
        u.take_state({"ready": None, "last_check": 1000, "seq": 3, "error_kind": None})   # a later successful check
        self.assertIsNone(u.error)
        # this server's own failure is superseded by any later record of the tray, even in the same second
        u = updates.Updates(None)
        u.take_state({"ready": None, "last_check": 1000, "seq": 5, "error_kind": None})
        u.note_fail(updates.Rejected("x"), 1000)
        u.take_state({"ready": None, "last_check": 1000, "seq": 5, "error_kind": None})
        self.assertEqual(u.error, updates.ERRORS["rejected"], "no new record of the tray: the failure stays")
        u.take_state({"ready": None, "last_check": 1000, "seq": 6, "error_kind": None})
        self.assertIsNone(u.error)

    def test_a_late_overlapping_poll_never_erases_a_newer_error(self):
        u = updates.Updates(None)
        u.take_state({"ready": None, "last_check": 1000, "seq": 3, "session": 7, "error_kind": None})
        u.take_state({"ready": None, "last_check": 1000, "seq": 5, "session": 7, "error_kind": "rejected"})
        self.assertEqual(u.error, updates.ERRORS["rejected"])
        u.take_state({"ready": None, "last_check": 1000, "seq": 4, "session": 7, "error_kind": None})   # a late poll
        self.assertEqual(u.error, updates.ERRORS["rejected"], "the older snapshot is ignored")
        u.take_state({"ready": None, "last_check": 1001, "seq": 6, "session": 7, "error_kind": None})
        self.assertIsNone(u.error, "a newer one still applies")

    def test_a_tray_restart_starts_the_numbers_again(self):
        u = updates.Updates(None)
        u.take_state({"ready": None, "last_check": 1000, "seq": 9, "session": 7, "error_kind": "rejected"})
        u.take_state({"ready": None, "last_check": 1100, "seq": 1, "session": 8, "error_kind": None})   # a new run
        self.assertIsNone(u.error, "a new session is accepted, its low number and all")
        u.take_state({"ready": None, "last_check": 1100, "seq": 0, "session": 8, "error_kind": None})
        u.take_state({"ready": None, "last_check": 1100, "seq": 2, "session": 8, "error_kind": "rejected"})
        self.assertEqual(u.error, updates.ERRORS["rejected"])
        # an older tray without numbers keeps the seconds fallback
        u = updates.Updates(None)
        u.note_fail(updates.Rejected("x"), 1000)
        u.take_state({"ready": None, "last_check": 1000, "error_kind": None})
        self.assertIsNone(u.error)

    def test_a_ready_update_shows_no_calm_note(self):
        u = updates.Updates(None)
        u.take_state({"ready": "9.9.9", "last_check": 100, "error_kind": "none"})
        self.assertEqual(u.latest, "9.9.9")
        self.assertIsNone(u.note)
        self.assertIsNone(u.error)

    def test_no_release_and_offline_show_a_calm_note_never_an_error(self):
        u = updates.Updates(None)
        for kind, text in (("none", "No update found right now. Statspad checks again later."), ("offline", "Couldn't reach GitHub, will try again later.")):
            u.take_state({"ready": None, "last_check": 100, "error_kind": kind})
            v = u.view()
            self.assertEqual((v["error"], v["note"], v["note_kind"]), (None, text, kind))
        u.take_state({"ready": None, "last_check": 100, "error_kind": "rejected"})      # a real error stays one
        self.assertEqual((u.view()["error"], u.view()["note"]), (updates.ERRORS["rejected"], None))
        u.take_state({"ready": None, "last_check": 200, "error_kind": None})
        self.assertEqual((u.view()["error"], u.view()["note"]), (None, None))
        u.note_fail(updates.NoRelease("none"), 300)                                   # the relayed check found no release
        self.assertEqual((u.error, u.note_kind), (None, "none"))

    def test_an_installed_copy_whose_tray_doesnt_answer_is_unavailable_not_from_source(self):
        self.tray.close()
        u = updates.Updates(None)
        with self.assertRaises(updates.Unavailable) as cm:
            updates.state()
        u.tray_gone(cm.exception)
        v = u.view()
        self.assertEqual((v["installed"], v["tray"], v["can_install"]), (True, "unavailable", False))
        self.assertEqual(v["error"], updates.ERRORS["unavailable"])
        with no_tray():
            u = updates.Updates(None)
            with self.assertRaises(updates.FromSource) as cm:
                updates.state()
            u.tray_gone(cm.exception)
            v = u.view()
        self.assertEqual((v["installed"], v["tray"], v["error"]), (False, "none", None))

    def test_a_ready_update_and_a_found_one_are_offered_a_later_tray_check_wins(self):
        u = updates.Updates(None)
        u.take_state({"ready": "99.0.0", "last_check": 100})
        self.assertEqual((u.latest, u.can_install), ("99.0.0", True))
        u.take_state({"ready": None, "last_check": 100})
        self.assertIsNone(u.latest, "pulled: the tray dropped it, so nothing is offered")
        u.note_found({"version": "99.0.1", "newer": True, "notes": ""}, 200)
        u.take_state({"ready": None, "last_check": 150})
        self.assertEqual(u.latest, "99.0.1", "the person's check is newer than the tray's last one")
        u.take_state({"ready": None, "last_check": 300})
        self.assertIsNone(u.latest, "a later check of the tray's knows better")

    def test_a_later_good_check_of_the_trays_clears_an_older_relay_failure(self):
        u = updates.Updates(None)
        u.take_state({"ready": None, "last_check": 100, "error_kind": None})
        u.note_fail(updates.Rejected("the relayed check failed"), 200)
        self.assertEqual(u.view()["error"], updates.ERRORS["rejected"])
        u.take_state({"ready": None, "last_check": 100, "error_kind": None})
        self.assertEqual(u.error, updates.ERRORS["rejected"], "the tray's check is older: the failure stands")
        u.take_state({"ready": None, "last_check": 300, "error_kind": "rejected"})
        self.assertIsNotNone(u.error, "a later check that failed too: still an error")
        u.take_state({"ready": None, "last_check": 300, "error_kind": None})
        self.assertIsNone(u.error, "a later good check: no stale error")
        self.assertIsNone(u.view()["error"])
        u.take_state({"ready": None, "last_check": 300, "error_kind": None})
        self.assertIsNone(u.error)

    def test_a_good_check_in_the_same_second_as_a_failure_clears_it(self):
        u = updates.Updates(None)
        u.note_fail(updates.Rejected("the relayed check failed"), 200)
        u.take_state({"ready": None, "last_check": 199, "error_kind": None})
        self.assertEqual(u.error, updates.ERRORS["rejected"])
        u.take_state({"ready": None, "last_check": 200, "error_kind": None})
        self.assertIsNone(u.error, "the clock counts whole seconds: as late is late enough")

    def test_a_tray_that_answers_again_after_a_restart_is_no_longer_shown_as_silent(self):
        u = updates.Updates(None)
        u.take_state({"ready": None, "last_check": 100, "error_kind": None})
        u.note_fail(updates.Unavailable("no answer"), 200)
        self.assertEqual((u.tray, u.view()["error"]), ("unavailable", updates.ERRORS["unavailable"]))
        # restarted: its state is in memory only, so it hasn't checked yet, and automatic checks may be off
        u.take_state({"ready": None, "last_check": None, "error_kind": None, "auto": False})
        self.assertEqual((u.tray, u.view()["error"]), ("ok", None))
        # what the restarted tray itself reports still shows
        u.note_fail(updates.Unavailable("no answer"), 300)
        u.take_state({"ready": None, "last_check": None, "error_kind": "rejected", "auto": False})
        self.assertEqual(u.view()["error"], updates.ERRORS["rejected"])


class Module(Base):
    """The module shows the tray's state and relays a person's clicks. It never checks or installs by itself."""
    H = {"X-Statspad-Setup": "1"}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.tray = FakeTray()
        self.addCleanup(self.tray.close)
        # on by default; each test starts it (turn_on) once the fake tray is in place
        self.on_at_start = modules.is_on(self.app, "updates")
        self.app["onboard"].state.modules["updates"] = False
        server.sync_modules(self.app)

    async def turn_on(self):
        self.app["onboard"].state.modules["updates"] = True
        server.sync_modules(self.app)

    async def until(self, cond, n=100):
        for _ in range(n):
            if cond():
                return
            await asyncio.sleep(0.02)

    async def test_on_by_default_and_off_means_nothing_is_asked(self):
        self.assertTrue(self.on_at_start)
        with self.tray.env():
            self.assertFalse(modules.is_on(self.app, "updates"))
            self.assertNotIn("update", self.app["jobs"])
            for body in ({"op": "check"}, {"op": "install"}, {"op": "auto", "auto": False}):
                r = await self.c.post("/setup/api/update", json=body, headers=self.H)
                self.assertEqual(r.status, 409, body)
                self.assertEqual((await r.json())["error"], "updates_off")
            await asyncio.sleep(0.2)
        self.assertEqual(self.tray.asked, [])

    async def test_the_old_server_side_auto_install_choice_is_gone(self):
        # an earlier version saved "auto_update" in setup.json: it is read as nothing and dropped at the next save
        f = self.data / "setup.json"
        f.write_text(json.dumps({"done": False, "modules": {}, "auto_update": True}), encoding="utf-8")
        st = onboard.State(self.data)
        self.assertFalse(hasattr(st, "auto_update"))
        st.save()
        self.assertNotIn("auto_update", json.loads(st.file.read_text(encoding="utf-8")))
        r = await self.c.post("/setup/api/save", json={"auto_update": True}, headers=self.H)
        self.assertEqual((r.status, (await r.json())["error"]), (400, "unknown_key"))

    async def test_from_source_says_how_to_update_and_asks_nothing(self):
        with no_tray():
            await self.turn_on()
            for op in ("check", "install"):
                r = await self.c.post("/setup/api/update", json={"op": op}, headers=self.H)
                self.assertEqual(r.status, 409)
                b = await r.json()
                self.assertEqual(b["error"], "from_source")
                self.assertIn("git pull", b["message"])
            body = await (await self.c.get("/setup/api/state")).json()
            self.assertFalse(body["updates"]["installed"])
            self.assertFalse(body["updates"]["can_install"])
            self.assertEqual(body["updates"]["tray"], "none")
        self.assertEqual(self.tray.asked, [])

    async def test_an_upgrade_with_the_old_settings_on_and_the_tray_switch_off_never_checks_or_installs(self):
        # an earlier version's saved choices: "Update check" on and "Install updates automatically" on; the tray's
        # new switch is off, and the tray even has a verified update waiting from a person's earlier click
        self.tray.answers["/update/state"] = (200, {"current": __version__, "auto": False, "automatic": False,
                                                    "ready": "9.0.0", "last_check": None, "last_error": None})
        (self.data / "setup.json").write_text(json.dumps({"done": False, "modules": {"updates": True},
                                                         "auto_update": True}), encoding="utf-8")
        self.app["onboard"].state = onboard.State(self.data)
        # FIRST_WAIT: the old daily scheduler's first delay; if it ever came back, it would ask at once here
        with self.tray.env(), mock.patch.object(updates, "POLL_EVERY", 0.02), \
                mock.patch.object(updates, "FIRST_WAIT", 0, create=True):
            await self.turn_on()
            await self.until(lambda: len(self.tray.asked) >= 5)
            await asyncio.sleep(0.2)
            await (await self.c.get("/setup/api/state")).json()    # the setup page's read asks nothing either
        self.assertGreaterEqual(len(self.tray.asked), 5)
        self.assertEqual({a for a in self.tray.asked}, {("GET", "/update/state", None)},
                         "only the loopback state: no check of the release feed, no install")
        self.assertIsNone(self.app["updates"].busy)
        self.assertIs(self.app["updates"].view()["auto"], False, "the tray's switch is what's shown")
        self.assertEqual(self.app["updates"].view()["available"], "9.0.0", "offered, waiting for a person")

    async def test_on_shows_the_trays_state_and_check_now_is_one_question(self):
        self.tray.answers["/update/state"] = (200, {"current": __version__, "auto": True, "automatic": True,
                                                    "ready": "9.0.0", "last_check": 1765000000, "last_error": None})
        with self.tray.env():
            r = await self.c.post("/setup/api/save", json={"modules": {"updates": True}}, headers=self.H)
            self.assertEqual(r.status, 200, await r.text())
            await self.until(lambda: self.app["updates"].latest)
            self.assertEqual(self.app["updates"].latest, "9.0.0")
            body = await (await self.c.get("/setup/api/state")).json()
            self.assertEqual(body["updates"]["available"], "9.0.0")
            self.assertTrue(body["updates"]["on"])
            self.assertTrue(body["updates"]["can_install"])
            self.assertTrue(body["updates"]["installed"])
            self.assertEqual(body["updates"]["tray"], "ok")
            self.assertEqual(body["updates"]["checked"], 1765000000)
            self.assertIn('"available":"9.0.0"', self.app["state"]["msg"]["update"])
            self.assertEqual({a[1] for a in self.tray.asked}, {"/update/state"})
            n = len(self.tray.asked)
            r = await self.c.post("/setup/api/update", json={"op": "check"}, headers=self.H)
            self.assertEqual(r.status, 200)
            self.assertEqual([a[1] for a in self.tray.asked[n:]], ["/update/check", "/update/state"],
                             "Check now: one question, then the tray's new state")

    async def test_a_failed_check_then_a_good_one_clears_the_error(self):
        self.tray.answers["/update/check"] = (502, {"error": "signature didn't verify for C:\\Users\\x\\a.exe",
                                                    "kind": "rejected"})
        self.tray.answers["/update/state"] = (200, {"auto": True, "automatic": True, "ready": None,
                                                    "last_check": 1765000000,
                                                    "last_error": {"kind": "rejected", "msg": "C:\\Users\\x"}})
        u = self.app["updates"]
        with self.tray.env():
            await self.turn_on()
            r = await self.c.post("/setup/api/update", json={"op": "check"}, headers=self.H)
            self.assertEqual(r.status, 502)
            msg = (await r.json())["message"]
            self.assertEqual(msg, updates.ERRORS["rejected"])
            self.assertNotIn("Users", json.dumps(u.view()))
            # the tray records the good check too (GET /update/state: last_check moves on, no error)
            self.tray.answers["/update/check"] = (200, {"version": __version__, "newer": False})
            self.tray.answers["/update/state"] = (200, {"auto": True, "automatic": True, "ready": None,
                                                        "last_check": int(time.time()) + 5, "last_error": None})
            r = await self.c.post("/setup/api/update", json={"op": "check"}, headers=self.H)
            self.assertEqual(r.status, 200, await r.text())
        self.assertIsNone(u.error)
        self.assertIsNone(u.latest)
        self.assertGreater(u.checked, 1765000000)

    async def test_check_now_with_no_release_or_no_network_answers_200_with_a_calm_note(self):
        u = self.app["updates"]
        with self.tray.env():
            await self.turn_on()
            for state in ("none", "offline"):
                self.tray.answers["/update/check"] = (200, {"version": __version__, "newer": False, "state": state})
                self.tray.answers["/update/state"] = (200, {"auto": True, "automatic": True, "ready": None,
                                                            "last_check": int(time.time()) + 5,
                                                            "last_error": {"kind": state, "msg": "404"}})
                r = await self.c.post("/setup/api/update", json={"op": "check"}, headers=self.H)
                self.assertEqual(r.status, 200, await r.text())
                v = (await r.json())["updates"]
                self.assertEqual((v["error"], v["note_kind"], v["note"]), (None, state, updates.ERRORS[state]))
            # an old tray (0.9.0) still answers 502 "offline" / "none" for the same two cases: the same calm result
            for kind in ("none", "offline"):
                self.tray.answers["/update/check"] = (502, {"error": "not found", "kind": kind})
                self.tray.answers["/update/state"] = (200, {"auto": True, "automatic": True, "ready": None,
                                                            "last_check": None, "last_error": None})
                r = await self.c.post("/setup/api/update", json={"op": "check"}, headers=self.H)
                self.assertEqual(r.status, 200, await r.text())
                self.assertEqual((u.error, u.note_kind), (None, kind))
            # a rejected check is still an error
            self.tray.answers["/update/check"] = (502, {"error": "bad signature", "kind": "rejected"})
            r = await self.c.post("/setup/api/update", json={"op": "check"}, headers=self.H)
            self.assertEqual(r.status, 502)

    async def test_a_failed_check_then_a_good_automatic_one_of_the_trays_clears_the_error(self):
        # the person's "Check now" fails at the relay (the tray says nothing usable); later the tray's own automatic
        # check succeeds: Overview must not keep showing the old failure
        self.tray.answers["/update/check"] = (200, ["not an object"])
        self.tray.answers["/update/state"] = (200, {"auto": True, "automatic": True, "ready": None,
                                                    "last_check": 1765000000, "last_error": None})
        u = self.app["updates"]
        with self.tray.env():
            await self.turn_on()
            r = await self.c.post("/setup/api/update", json={"op": "check"}, headers=self.H)
            self.assertEqual(r.status, 502, await r.text())
            self.assertIsNotNone(u.view()["error"], "the failed check is shown")
            await updates.refresh(self.app)
            self.assertIsNotNone(u.view()["error"], "the tray's last check is older than the failure: still shown")
            self.tray.answers["/update/state"] = (200, {"auto": True, "automatic": True, "ready": None,
                                                        "last_check": int(time.time()) + 5, "last_error": None})
            await updates.refresh(self.app)
        self.assertIsNone(u.view()["error"])
        self.assertIsNone(u.error)
        self.assertIn('"error":null', self.app["state"]["msg"]["update"])

    async def test_install_from_setup_starts_and_reports_back(self):
        u = self.app["updates"]
        gate = threading.Event()

        def slow_install():          # the tray app confirming, downloading and verifying: on the worker thread
            gate.wait(5)
            return "9.0.0"
        with self.tray.env(), mock.patch.object(updates, "install", slow_install):
            await self.turn_on()
            r = await self.c.post("/setup/api/update", json={"op": "install"}, headers=self.H)
            self.assertEqual(r.status, 200, await r.text())
            self.assertEqual((await r.json())["updates"]["busy"], "downloading", "answers before the download ends")
            r = await self.c.post("/setup/api/update", json={"op": "install"}, headers=self.H)
            self.assertEqual(r.status, 409, "one install at a time")
            gate.set()
            await self.until(lambda: u.busy == "installing")
            self.assertEqual((u.busy, u.error), ("installing", None))
            self.assertIn('"busy":"installing"', self.app["state"]["msg"]["update"])

    async def test_the_switch_relays_then_shows_the_trays_new_state(self):
        u = self.app["updates"]
        self.tray.answers["/update/auto"] = (200, {"auto": False})
        with self.tray.env():
            await self.turn_on()
            await self.until(lambda: u.state)
            self.tray.answers["/update/state"] = (200, {"current": __version__, "auto": False, "automatic": True,
                                                        "ready": None, "last_check": None, "last_error": None})
            n = len(self.tray.asked)
            self.assertIsNone(await updates.run_set_auto(self.app, False))
            self.assertEqual([a[:2] for a in self.tray.asked[n:]], [("POST", "/update/auto"), ("GET", "/update/state")])
            self.assertIs(u.view()["auto"], False)
            self.assertIn('"auto":false', self.app["state"]["msg"]["update"])
            # the tray couldn't keep it: a fixed text, never the tray's message (it can name local paths)
            self.tray.answers["/update/auto"] = (500, {"error": "C:\\Users\\x\\updates.json", "kind": "not_saved"})
            self.assertEqual(await updates.run_set_auto(self.app, True), updates.ERRORS["not_saved"])
            with self.assertRaises(ValueError):
                await updates.run_set_auto(self.app, "on")
        with no_tray():
            n = len(self.tray.asked)
            self.assertEqual(await updates.run_set_auto(self.app, True), updates.FROM_SOURCE)
            self.assertEqual(len(self.tray.asked), n, "from source nothing is asked")

    async def test_the_switch_from_setup_and_settings(self):
        """POST /setup/api/update {"op": "auto"}: the setup page and the app's Settings change the tray's switch."""
        u = self.app["updates"]
        self.tray.answers["/update/auto"] = (200, {"auto": False})
        with self.tray.env():
            await self.turn_on()
            for bad in ({"op": "auto"}, {"op": "auto", "auto": "off"}, {"op": "auto", "auto": 0}):
                r = await self.c.post("/setup/api/update", json=bad, headers=self.H)
                self.assertEqual((r.status, (await r.json())["error"]), (400, "bad_auto"), bad)
            r = await self.c.post("/setup/api/update", json={"op": "auto", "auto": False})   # no CSRF header
            self.assertEqual(r.status, 403)
            self.assertNotIn("/update/auto", [a[1] for a in self.tray.asked])
            self.tray.answers["/update/state"] = (200, {"current": __version__, "auto": False, "automatic": True,
                                                        "ready": None, "last_check": None, "last_error": None})
            r = await self.c.post("/setup/api/update", json={"op": "auto", "auto": False}, headers=self.H)
            self.assertEqual(r.status, 200, await r.text())
            self.assertIs((await r.json())["updates"]["auto"], False, "the tray's new state comes back")
            self.assertIn(("POST", "/update/auto", {"auto": False}), self.tray.asked)
            self.assertIs(u.view()["auto"], False)
            # the tray couldn't keep it: a fixed text
            self.tray.answers["/update/auto"] = (500, {"error": "C:\\Users\\x\\updates.json", "kind": "not_saved"})
            r = await self.c.post("/setup/api/update", json={"op": "auto", "auto": True}, headers=self.H)
            self.assertEqual(r.status, 502)
            b = await r.json()
            self.assertEqual((b["error"], b["message"]), ("not_saved", updates.ERRORS["not_saved"]))
        with no_tray():
            r = await self.c.post("/setup/api/update", json={"op": "auto", "auto": True}, headers=self.H)
            self.assertEqual((r.status, (await r.json())["error"]), (409, "from_source"))

    async def test_the_switch_needs_a_session_on_a_lan_screen(self):
        from tests.test_setup import LAN
        with self.tray.env():
            await self.turn_on()
            self.app["onboard"].state.done = True
            r = await self.c.post("/setup/api/update", json={"op": "auto", "auto": False}, headers=dict(self.H, **LAN))
            self.assertEqual(r.status, 401)
        self.assertNotIn("/update/auto", [a[1] for a in self.tray.asked])

    async def test_a_screen_with_admin_changes_the_switch_over_its_socket(self):
        sent = []

        class WS:
            async def send_json(self, m):
                sent.append(m)
        self.tray.answers["/update/auto"] = (200, {"auto": True})
        with self.tray.env():
            await self.turn_on()
            await server.handle_update(self.app, WS(), {"type": "update", "op": "auto", "auto": "yes"})
            await server.handle_update(self.app, WS(), {"type": "update", "op": "auto", "auto": True})
            self.app["demo"] = True
            await server.handle_update(self.app, WS(), {"type": "update", "op": "auto", "auto": True})
        self.assertEqual([(m["ok"], m["error"]) for m in sent],
                         [(False, "auto must be true or false"), (True, None), (False, "The demo doesn't update")])
        self.assertEqual([a for a in self.tray.asked if a[1] == "/update/auto"], [("POST", "/update/auto", {"auto": True})])

    async def test_a_refused_install_is_shown_as_a_fixed_text(self):
        u = self.app["updates"]
        self.tray.answers["/update/install"] = (502, {"error": "the update's signature didn't verify",
                                                      "kind": "rejected"})
        with self.tray.env():
            await self.turn_on()
            r = await self.c.post("/setup/api/update", json={"op": "install"}, headers=self.H)
            self.assertEqual(r.status, 200)
            await self.until(lambda: not u.busy)
            self.assertIsNone(u.busy)
            self.assertEqual(u.error, updates.ERRORS["rejected"])
            body = await (await self.c.get("/setup/api/state")).json()
            self.assertEqual(body["updates"]["error"], updates.ERRORS["rejected"])
            self.assertNotIn("signature didn", json.dumps(body["updates"]))
        self.assertNotIn(("GET", "/update/check", None), self.tray.asked, "an install is never a check of ours")


class Permissions(unittest.TestCase):
    def test_a_screen_needs_admin_to_update_and_view_to_see_it(self):
        from statspad import access
        self.assertEqual(access.MSG_PERM["update"], "admin")
        self.assertEqual(access.OUT_PERM["update"], "view")
        m = modules.BY_ID["updates"]
        self.assertTrue(m.default_on, "on: it only shows the tray's state and asks the tray, never GitHub")
        self.assertEqual([list(m.messages), list(m.pushes), list(m.tasks)], [["update"]] * 3)


if __name__ == "__main__":
    unittest.main()
