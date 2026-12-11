# SPDX-License-Identifier: AGPL-3.0-or-later
"""First-run setup API (statspad/onboard.py, contract docs/setup-api.md): who may call it, the one-time setup code
that pairs the owner screen, admin sign-in afterwards, secrets only in the (mocked) keychain, modules, buttons,
weather, pairing from the setup page, autostart (a stand-in, never the real Task Scheduler) and the browser guard.
No network: calendar and city search are mocked."""
import asyncio
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from statspad import feeds, macros, onboard, pairing, server
from tests.helpers import WINDOWS_FEATURES, pair, signed_in

CFG = {"lhm_url": "", "actions": [
    {"id": "mine", "label": "My script", "type": "hotkey", "keys": "ctrl+alt+m"}],
    "location": None, "markets": [], "usage": False, "media": False, "pc": False, "battery": False,
    "assistant": {"enabled": True, "actions": ["mine"]}}
H = {"X-Statspad-Setup": "1"}
LAN = {"X-Test-Remote": "192.168.1.50", "Host": "192.168.1.2:8790"}
SECRET_URL = "https://calendar.example/private-abc123/basic.ics"
SECRET_KEY = "sk-test-0123456789abcdefghijklmnop"  # gitleaks:allow (fake test value)


class MemSecrets(pairing.Secrets):
    """The OS keychain, mocked: an in-memory store, nothing written to disk."""

    def __init__(self, data_dir):
        super().__init__(data_dir, use_keyring=False)
        self.where, self.mem = "keychain", {}

    def _read(self, name):
        return self.mem.get(name)

    def _write(self, name, value):
        self.mem[name] = value

    def drop(self, name):
        self.cache.pop(name, None)
        self.mem.pop(name, None)


@web.middleware
async def fake_remote(req, handler):
    """Tests pretend to be a tablet on the LAN with X-Test-Remote."""
    r = req.headers.get("X-Test-Remote")
    return await handler(req.clone(remote=r) if r else req)


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # no network from feeds restarted by a save (weather, markets, calendar) or from city search
        self.patches = [mock.patch.object(feeds, n, side_effect=RuntimeError("no network in tests"))
                        for n in ("fetch_weather", "fetch_markets", "geocode", "fetch_calendar")]
        for p in self.patches:
            p.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.cfg = json.loads(json.dumps(CFG))
        (self.data / "config.json").write_text(json.dumps(self.cfg), encoding="utf-8")
        self.secrets = MemSecrets(self.data)
        self.app = server.make_app(self.cfg, self.data, secret_store=self.secrets)
        self.app.middlewares.insert(0, fake_remote)
        ob = self.app["onboard"]
        ob.autostart = onboard.FakeAutostart()
        ob.detect_ollama = lambda: {"found": True, "models": ["llama3.2:3b"]}
        self.c = TestClient(TestServer(self.app))
        await self.c.start_server()

    async def asyncTearDown(self):
        await self.c.close()
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    async def state(self, headers=None):
        return await (await self.c.get("/setup/api/state", headers=headers)).json()

    async def save(self, body, headers=None, status=200):
        r = await self.c.post("/setup/api/save", json=body, headers=dict(H, **(headers or {})))
        self.assertEqual(r.status, status, await r.text())
        return await r.json()

    def on_disk(self):
        """Every file Statspad wrote in the data folder, as one string."""
        return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in self.data.rglob("*") if p.is_file())


class Access(Base):
    async def test_pc_itself_sees_everything_and_the_code(self):
        s = await self.state()
        self.assertEqual((s["is_local"], s["session"], s["setup_done"]), (True, "local", False))
        self.assertRegex(s["setup_code"], r"^\d{6}$")
        self.assertEqual(s["weather"]["source"], "default")
        self.assertEqual(s["assistant"]["name"], "Statsy")
        self.assertEqual(s["default_perms"], ["view", "media"])

    async def test_setup_flags_a_port_screens_cant_find_by_themselves(self):
        # PORT-3 option B: outside 8790-8799 the setup page shows the address to type in a screen's doctor
        for port, outside in ((8790, False), (8799, False), (8800, True), (51234, True), (8789, True)):
            with mock.patch.object(onboard.access, "port_of", return_value=port):
                h = (await self.state())["host"]
            self.assertEqual((h["port"], h["port_outside"]), (port, outside), port)
            self.assertTrue(h["lan_url"].endswith(":%d/" % port))
            self.assertIs(h["port_forced"], False)

    async def test_setup_doesnt_call_a_chosen_port_busy(self):
        # with STATSPAD_PORT / --port the usual ports weren't busy; the port was set on purpose
        self.app["rt"]["port_forced"] = True
        with mock.patch.object(onboard.access, "port_of", return_value=9100):
            h = (await self.state())["host"]
        self.assertEqual((h["port_outside"], h["port_forced"]), (True, True))
        page = (Path(__file__).resolve().parents[1] / "web" / "setup.html").read_text(encoding="utf-8")
        i = page.index("S.host.port_forced ?")
        forced, busy = page[i:i + 400].split("'")[1], page[i:i + 400].split("'")[3]
        self.assertIn("set on purpose", forced)
        self.assertNotIn("busy", forced)
        self.assertIn("busy", busy)

    async def test_first_run_sends_the_dashboard_to_setup(self):
        r = await self.c.get("/", allow_redirects=False)
        self.assertEqual((r.status, r.headers["Location"]), (302, "/setup"))
        r = await self.c.get("/", allow_redirects=False, headers=LAN)
        self.assertEqual(r.status, 302)

    async def test_lan_without_a_session_is_locked(self):
        s = await self.state(LAN)
        self.assertEqual(s, {"setup_done": False, "is_local": False, "needs_code": True, "needs_signin": False,
                             "host": {"name": self.app["pairing"].device["name"]}})
        self.assertNotIn("setup_code", json.dumps(s))
        for path in ("/setup/api/save", "/setup/api/pair/start", "/setup/api/finish", "/setup/api/screens/perms"):
            r = await self.c.post(path, json={"name": "x"}, headers=dict(H, **LAN))
            self.assertEqual(r.status, 401, path)
        for path in ("/setup/api/pair/pending", "/setup/api/weather/search?q=Berlin"):
            self.assertEqual((await self.c.get(path, headers=LAN)).status, 401, path)

    async def test_loopback_client_asking_for_a_lan_host_is_not_the_pc(self):
        """A LAN page can't borrow the PC's rights through a relay: loopback counts only with a loopback Host."""
        s = await self.state({"Host": "192.168.1.2:8790"})
        self.assertFalse(s["is_local"])
        self.assertNotIn("setup_code", s)

    async def test_post_needs_the_setup_header(self):
        r = await self.c.post("/setup/api/save", json={"name": "Office"})
        self.assertEqual((r.status, (await r.json())["error"]), (403, "csrf"))
        r = await self.c.post("/setup/api/save", json={"name": "Office"}, headers=dict(H, Origin="http://evil.example"))
        self.assertEqual(r.status, 403)                                      # another site's page: refused

    async def test_one_time_code_pairs_the_tablet_as_owner(self):
        code = (await self.state())["setup_code"]
        r = await self.c.post("/setup/api/unlock", json={"code": "000000" if code != "000000" else "111111",
                                                         "name": "x"}, headers=dict(H, **LAN))
        self.assertEqual((r.status, (await r.json())["error"]), (403, "bad_code"))
        r = await self.c.post("/setup/api/unlock", json={"code": code, "name": "Kitchen iPad"}, headers=dict(H, **LAN))
        self.assertEqual(r.status, 200)
        b = await r.json()
        self.assertEqual(b["screen"]["perms"], list(pairing.PERMS))
        sid, key = b["screen"]["id"], b["key"]
        s = await self.state(LAN)                                             # the cookie is the session now
        self.assertEqual((s["session"], s["is_local"]), ("owner", False))
        self.assertNotIn("setup_code", s)
        self.assertEqual([x["owner"] for x in s["screens"]], [True])
        # the key it got signs the tablet in on the dashboard
        ws = await self.c.ws_connect("/ws")
        ch = await ws.receive_json(timeout=3)
        await ws.send_json({"type": "auth", "sid": sid, "mac": pairing.hmac_hex(key, "auth|" + ch["n"])})
        self.assertTrue((await ws.receive_json(timeout=3))["ok"])
        await ws.close()
        # the code worked once: a second tablet can't reuse it, and the PC shows a new one
        self.c.session.cookie_jar.clear()
        r = await self.c.post("/setup/api/unlock", json={"code": code, "name": "y"}, headers=dict(H, **LAN))
        self.assertEqual(r.status, 403)
        self.assertNotEqual((await self.state())["setup_code"], code)

    async def test_code_guessing_is_rate_limited(self):
        code = (await self.state())["setup_code"]
        wrong = "%06d" % ((int(code) + 1) % 10 ** 6)
        for _ in range(5):
            await self.c.post("/setup/api/unlock", json={"code": wrong}, headers=dict(H, **LAN))
        r = await self.c.post("/setup/api/unlock", json={"code": code}, headers=dict(H, **LAN))
        self.assertEqual(r.status, 429)
        self.assertGreater((await r.json())["retry"], 0)

    def lan(self, n):
        return dict(H, **{"X-Test-Remote": "192.168.1.%d" % n, "Host": "192.168.1.2:8790"})

    async def test_code_expires_after_ten_minutes_and_no_new_one_appears_by_itself(self):
        """A code lives 10 min; after that there is no code until someone at the PC asks."""
        ob, now = self.app["onboard"], [1000.0]
        ob.clock = lambda: now[0]
        announced = []
        ob.on_new_code = announced.append
        old = ob.new_code()
        s = await self.state()
        self.assertEqual((s["setup_code"], s["setup_code_expires_in"]), (old, 600))
        now[0] += 601
        s = await self.state()                                               # the PC page polling: no new code
        self.assertEqual((s["setup_code"], s["setup_code_expires_in"]), (None, 0))
        self.assertIsNone(ob.current_code())
        self.assertEqual(announced, [old])
        r = await self.c.post("/setup/api/unlock", json={"code": old, "name": "x"}, headers=self.lan(50))
        self.assertEqual((r.status, (await r.json())["error"]), (403, "no_code"))
        # someone at the PC: opening the setup page, or its "New code" button
        self.assertEqual((await self.c.get("/setup", headers=LAN)).status, 200)            # the LAN: no code
        self.assertIsNone(ob.code)
        await self.c.get("/setup")
        self.assertIsNotNone(ob.code)
        first = ob.code
        await self.c.get("/setup")
        self.assertEqual(ob.code, first)                                     # only when there is none
        r = await self.c.post("/setup/api/code", json={}, headers=self.lan(51))
        self.assertEqual(r.status, 401)                                      # never from the LAN
        s = await (await self.c.post("/setup/api/code", json={}, headers=H)).json()
        self.assertNotEqual(s["setup_code"], None)
        self.assertEqual(announced[1:], [first, s["setup_code"]])            # the terminal prints each new code

    async def test_ten_wrong_guesses_burn_the_code_and_leave_none(self):
        """10 wrong guesses from many addresses throw the code away; no replacement appears; guesses
        while there is no code get no_code and still count against the limits."""
        ob = self.app["onboard"]
        announced = []
        ob.on_new_code = announced.append
        code = ob.code
        wrong = "%06d" % ((int(code) + 1) % 10 ** 6)
        for i in range(9):
            await self.c.post("/setup/api/unlock", json={"code": wrong}, headers=self.lan(60 + i))
        self.assertEqual(ob.code, code)                                      # 9 wrong: still the same code
        await self.c.post("/setup/api/unlock", json={"code": wrong}, headers=self.lan(70))
        self.assertIsNone(ob.code)                                           # the 10th burned it
        self.assertIsNone((await self.state())["setup_code"])
        self.assertEqual(announced, [])
        before = len(ob.code_all.fails.get("*", []))
        r = await self.c.post("/setup/api/unlock", json={"code": code, "name": "x"}, headers=self.lan(71))
        b = await r.json()
        self.assertEqual((r.status, b["error"]), (403, "no_code"))
        self.assertIn("On the PC", b["message"])
        for _ in range(4):                                                   # 5 from one address: locked out
            await self.c.post("/setup/api/unlock", json={"code": code}, headers=self.lan(71))
        r = await self.c.post("/setup/api/unlock", json={"code": code}, headers=self.lan(71))
        self.assertEqual(r.status, 429)
        self.assertEqual(len(ob.code_all.fails.get("*", [])), before + 5)   # each no_code guess counted
        self.assertEqual(self.app["pairing"].screens, {})

    async def test_a_used_code_is_not_replaced(self):
        code = self.app["onboard"].code
        r = await self.c.post("/setup/api/unlock", json={"code": code, "name": "Tablet"}, headers=self.lan(50))
        self.assertEqual(r.status, 200)
        self.assertIsNone(self.app["onboard"].code)

    async def test_session_is_bound_to_its_address_absolute_and_rechecks_admin(self):
        """A copied cookie from another address is nothing; 30 min from sign-in, however busy; an owner
        session ends when its screen loses admin."""
        ob, now = self.app["onboard"], [1000.0]
        ob.clock = lambda: now[0]
        code = ob.new_code()
        r = await self.c.post("/setup/api/unlock", json={"code": code, "name": "Tablet"}, headers=dict(H, **LAN))
        sid = (await r.json())["screen"]["id"]
        self.assertEqual((await self.state(LAN))["session"], "owner")
        other = {"X-Test-Remote": "192.168.1.66", "Host": "192.168.1.2:8790"}
        self.assertNotIn("session", await self.state(other))                # same cookie, another address
        self.assertEqual((await self.c.post("/setup/api/save", json={"name": "x"}, headers=dict(H, **other))).status, 401)
        for _ in range(17):                                                  # busy for 28 min: no extension
            now[0] += 100
            self.assertEqual((await self.state(LAN))["session"], "owner")
        now[0] += 101
        self.assertNotIn("session", await self.state(LAN))
        # a fresh owner session, then admin is taken away from the owner screen
        self.c.session.cookie_jar.clear()
        p = self.app["pairing"]
        n = (await (await self.c.get("/setup/api/challenge", headers=LAN)).json())["n"]
        r = await self.c.post("/setup/api/signin", headers=dict(H, **LAN),
                              json={"sid": sid, "n": n, "mac": pairing.hmac_hex(p.key_of(p.screens[sid]), "setup|" + n)})
        self.assertEqual(r.status, 200)
        tok = next(iter(ob.sessions))
        ob.sessions[tok]["kind"] = "owner"                                   # as if it came from the code
        self.assertEqual((await self.state(LAN))["session"], "owner")
        p.set_perms(sid, ["view", "media"])
        self.assertEqual((await self.c.post("/setup/api/save", json={"name": "x"}, headers=dict(H, **LAN))).status, 401)

    async def test_after_setup_the_pc_needs_the_admin_key_or_a_one_time_link(self):
        """Once setup is done, another local user or process on this PC gets nothing without the key."""
        key, sid = pair(self.app, ["view", "media"])
        await self.c.post("/setup/api/finish", json={}, headers=H)            # still allowed: setup not done yet
        s = await self.state()
        self.assertEqual((s["is_local"], s["needs_signin"], "session" in s), (False, True, False))
        for path, body in (("/setup/api/save", {"name": "x"}), ("/setup/api/pair/start", {}),
                           ("/setup/api/pair/approve", {"id": "x"}),
                           ("/setup/api/screens/perms", {"id": sid, "perms": list(pairing.PERMS)}),
                           ("/setup/api/finish", {})):
            r = await self.c.post(path, json=body, headers=H)
            self.assertEqual(r.status, 401, path)
        for path in ("/setup/api/pair/pending", "/setup/api/weather/search?q=Berlin"):
            self.assertEqual((await self.c.get(path)).status, 401, path)
        self.assertEqual(self.app["pairing"].screens[sid]["perms"], ["view", "media"])
        bad = {"X-Statspad-Admin": "guess"}
        self.assertEqual((await self.c.post("/setup/api/save", json={"name": "x"}, headers=dict(H, **bad))).status, 401)
        # with the key (the CLI's way): local
        adm = {"X-Statspad-Admin": self.app["admin_key"]}
        self.assertEqual((await self.state(adm))["session"], "local")
        # the one-time link `statspad setup` opens: needs the key to mint, works once, only on this PC
        self.assertEqual((await self.c.post("/pc/api/setup/link")).status, 403)
        link = await (await self.c.post("/pc/api/setup/link", headers=adm)).json()
        self.assertEqual(link["expires_in"], 120)
        path = link["url"][link["url"].index("/setup/open"):]
        self.assertEqual((await self.c.get(path, headers=LAN, allow_redirects=False)).status, 403)  # LAN: no
        link = await (await self.c.post("/pc/api/setup/link", headers=adm)).json()
        path = link["url"][link["url"].index("/setup/open"):]
        r = await self.c.get(path, allow_redirects=False)
        self.assertEqual(r.status, 302)
        m = re.fullmatch(r"/setup#s=([A-Za-z0-9_-]{32})", r.headers["Location"])
        self.assertTrue(m, r.headers["Location"])
        self.assertNotIn("Set-Cookie", r.headers)                             # never a cookie
        ses = {onboard.SESSION_HEADER: m.group(1)}
        self.assertEqual((await self.state(ses))["session"], "local")         # the header, no key
        self.assertNotIn("session", await self.state())                       # nothing without it
        self.assertEqual((await self.c.post("/setup/api/save", json={"name": "Studio PC"},
                                            headers=dict(H, **ses))).status, 200)
        self.assertEqual((await self.c.get(path, allow_redirects=False)).status, 403)               # used once
        self.assertEqual((await self.c.post("/setup/api/save", json={"name": "y"}, headers=H)).status, 401)
        ob, now = self.app["onboard"], [5000.0]
        ob.clock = lambda: now[0]
        link = await (await self.c.post("/pc/api/setup/link", headers=adm)).json()
        now[0] += 121
        path = link["url"][link["url"].index("/setup/open"):]
        self.assertEqual((await self.c.get(path, allow_redirects=False)).status, 403)               # expired

    async def test_after_setup_only_admin_screens_sign_in(self):
        await self.c.post("/setup/api/finish", json={}, headers=H)
        self.assertNotIn("setup_code", await self.state())
        r = await self.c.post("/setup/api/unlock", json={"code": "123456"}, headers=dict(H, **LAN))
        self.assertEqual((await r.json())["error"], "setup_done")
        admin_key, admin_sid = pair(self.app, ["view", "admin"])
        view_key, view_sid = pair(self.app, ["view", "media"])

        async def sign(sid, key, prefix="setup|"):
            n = (await (await self.c.get("/setup/api/challenge", headers=LAN)).json())["n"]
            return await self.c.post("/setup/api/signin", headers=dict(H, **LAN),
                                     json={"sid": sid, "n": n, "mac": pairing.hmac_hex(key, prefix + n)})

        r = await sign(view_sid, view_key)
        self.assertEqual((r.status, (await r.json())["error"]), (403, "not_admin"))
        r = await sign(admin_sid, admin_key, "auth|")                         # a WebSocket answer doesn't count
        self.assertEqual((r.status, (await r.json())["error"]), (403, "bad_signin"))
        self.assertEqual((await sign(admin_sid, admin_key)).status, 200)
        self.assertEqual((await self.state(LAN))["session"], "admin")
        await self.save({"name": "Studio PC"}, LAN)
        self.assertEqual(self.app["pairing"].device["name"], "Studio PC")
        # taking admin away ends that session at once
        self.app["pairing"].set_perms(admin_sid, ["view"])
        self.assertEqual((await self.c.post("/setup/api/save", json={"name": "x"}, headers=dict(H, **LAN))).status, 401)

    async def test_a_challenge_works_once(self):
        key, sid = pair(self.app, ["view", "admin"])
        n = (await (await self.c.get("/setup/api/challenge", headers=LAN)).json())["n"]
        body = {"sid": sid, "n": n, "mac": pairing.hmac_hex(key, "setup|" + n)}
        self.assertEqual((await self.c.post("/setup/api/signin", json=body, headers=dict(H, **LAN))).status, 200)
        self.c.session.cookie_jar.clear()
        self.assertEqual((await self.c.post("/setup/api/signin", json=body, headers=dict(H, **LAN))).status, 403)

    async def test_an_install_with_paired_screens_skips_setup(self):
        pair(self.app)
        app2 = server.make_app(self.cfg, self.data, secret_store=self.secrets)
        self.assertTrue(onboard.done(app2))
        self.assertIsNone(app2["onboard"].code)


class Storage(Base):
    async def test_secrets_go_to_the_keychain_only(self):
        with mock.patch.object(feeds, "fetch_calendar", return_value={"events": [{"title": "a"}, {"title": "b"}]}):
            v = await (await self.c.post("/setup/api/calendar/validate", json={"url": "webcal://calendar.example/"
                                                                                       "private-abc123/basic.ics"},
                                         headers=H)).json()
            self.assertEqual(v, {"ok": True, "events": 2})
            s = await self.save({"calendar_url": SECRET_URL})
        s2 = await self.save({"assistant": {"provider": "openai", "key": SECRET_KEY}})
        self.assertTrue(s["calendar"]["set"])
        self.assertEqual(s2["assistant"]["key_set"], {"openai": True, "anthropic": False})
        self.assertEqual(self.secrets.mem["calendar_url"], SECRET_URL)
        self.assertEqual(self.secrets.mem["key_openai"], SECRET_KEY)
        disk = self.on_disk()
        for secret in (SECRET_URL, "private-abc123", SECRET_KEY):  # gitleaks:allow
            self.assertNotIn(secret, disk)                                  # setup.json, settings.json, config.json
            self.assertNotIn(secret, json.dumps(s) + json.dumps(s2))          # and never in a response
        st = json.loads((self.data / "setup.json").read_text(encoding="utf-8"))
        self.assertEqual(st["provider"], "openai")
        await self.save({"calendar_url": None})
        self.assertNotIn("calendar_url", self.secrets.mem)
        self.assertFalse((await self.state())["calendar"]["set"])

    async def test_without_a_keychain_calendar_and_keys_cant_be_saved(self):
        """No keychain -> 503 no_keychain with the reason; nothing secret reaches the data folder."""
        plain = pairing.Secrets(self.data, use_keyring=False)
        self.app["pairing"].secrets = plain
        s = await self.state()
        self.assertFalse(s["keychain"])
        with mock.patch.object(feeds, "fetch_calendar", return_value={"events": []}) as fetch:
            b = await self.save({"calendar_url": SECRET_URL}, status=503)
        fetch.assert_not_called()                                            # refused before fetching the link
        self.assertEqual(b["error"], "no_keychain")
        self.assertIn("keychain", b["message"])
        b = await self.save({"assistant": {"provider": "openai", "key": SECRET_KEY}}, status=503)
        self.assertEqual(b["error"], "no_keychain")
        await self.save({"assistant": {"provider": "anthropic"}}, status=503)
        s = await self.save({"assistant": {"provider": "ollama", "model": "llama3.2:3b"}})   # no secret: fine
        self.assertEqual(s["assistant"]["key_set"], {"openai": False, "anthropic": False})
        self.assertFalse(s["calendar"]["set"])
        disk = self.on_disk()
        for secret in (SECRET_URL, "private-abc123", SECRET_KEY):  # gitleaks:allow
            self.assertNotIn(secret, disk)
        self.assertTrue((await self.state())["keychain"] is False)
        self.app["pairing"].secrets = self.secrets
        self.assertTrue((await self.state())["keychain"])

    async def test_the_pages_cannot_be_framed(self):
        for path in ("/", "/p", "/setup"):
            r = await self.c.get(path, allow_redirects=False)
            self.assertEqual(r.headers.get("X-Frame-Options"), "DENY", path)
            self.assertIn("frame-ancestors 'none'", r.headers.get("Content-Security-Policy", ""), path)

    async def test_bad_calendar_and_keys_are_refused(self):
        for url in ("http://calendar.example/x.ics", "file:///C:/x.ics", "not a link", "https://"):
            r = await self.c.post("/setup/api/calendar/validate", json={"url": url}, headers=H)
            self.assertEqual(r.status, 400, url)
        with mock.patch.object(feeds, "fetch_calendar", side_effect=ValueError("no VCALENDAR")):
            r = await self.c.post("/setup/api/calendar/validate", json={"url": SECRET_URL}, headers=H)
            b = await r.json()
            self.assertEqual((r.status, b["error"]), (400, "not_ics"))
            self.assertNotIn("private-abc123", b["message"])
            self.assertNotIn("ValueError", b["message"])                  # no exception class as an oracle
            await self.save({"calendar_url": SECRET_URL}, status=400)
        self.assertNotIn("calendar_url", self.secrets.mem)
        await self.save({"assistant": {"provider": "anthropic"}}, status=400)           # no key saved yet
        await self.save({"assistant": {"provider": "anthropic", "key": "short"}}, status=400)
        await self.save({"assistant": {"provider": "ollama", "model": "not-installed"}}, status=400)
        s = await self.save({"assistant": {"provider": "ollama", "model": "llama3.2:3b"}})
        self.assertEqual((s["assistant"]["provider"], s["assistant"]["model"]), ("ollama", "llama3.2:3b"))
        await self.save({"name": "a", "modules": {}}, status=400)                       # one key per request

    async def test_modules_are_saved_and_shape_the_dashboard(self):
        s = await self.state()
        on = {m["id"]: m["on"] for m in s["modules"]}
        self.assertFalse(on["markets"])                                                 # optional, off by default
        self.assertTrue(on["weather"])
        self.assertFalse(self.app["onboard"].module_on("markets"))
        s = await self.save({"modules": {"markets": True, "clock": False, "weather": False}})
        on = {m["id"]: m["on"] for m in s["modules"]}
        self.assertEqual((on["markets"], on["clock"], on["weather"]), (True, False, False))
        pages = self.app["settings"].get("pages")
        self.assertIn("markets", pages)
        self.assertNotIn("clock", pages)
        self.assertNotIn("weather", [t["id"] for t in self.app["settings"].get("home")])
        # survives a restart
        app2 = server.make_app(self.cfg, self.data, secret_store=self.secrets)
        self.assertTrue(app2["onboard"].module_on("markets"))
        self.assertFalse(app2["onboard"].module_on("clock"))
        self.assertNotIn("clock", app2["settings"].get("pages"))
        s = await self.save({"modules": {"clock": True}})
        self.assertIn("clock", self.app["settings"].get("pages"))
        # unknown or unsupported modules are refused
        await self.save({"modules": {"nope": True}}, status=400)
        await self.save({"modules": {"battery": True}}, status=400)                     # "battery": false in config

    @WINDOWS_FEATURES
    async def test_macro_templates_go_to_config_and_keep_hand_written_buttons(self):
        s = await self.save({"macros": ["lock", "mute", "play_pause"]})
        self.assertEqual(sorted(s["macros"]), ["lock", "mute", "play_pause"])
        cfg = json.loads((self.data / "config.json").read_text(encoding="utf-8"))
        self.assertEqual([a["id"] for a in cfg["actions"]], ["play_pause", "mute", "lock", "mine"])
        mine = ["mine"] if macros.here() == "win" else []           # a Windows hotkey: a Mac keeps it but doesn't offer it
        self.assertIn("lock", self.app["actions"])
        self.assertEqual([i for i in ("mine",) if i in self.app["actions"]], mine)
        s = await self.save({"macros": ["mute"]})
        self.assertNotIn("lock", self.app["actions"])
        self.assertEqual(self.app["assistant"].allowed, mine)
        await self.save({"macros": ["shutdown"]}, status=400)                           # templates only

    async def test_weather_default_search_and_device(self):
        s = await self.state()
        self.assertEqual(s["weather"]["source"], "default")
        with mock.patch.object(feeds, "geocode", return_value=[{"name": "Berlin", "place": "Berlin, Germany",
                                                                "lat": 52.52, "lon": 13.41}]):
            res = await (await self.c.get("/setup/api/weather/search?q=Berl")).json()
        self.assertEqual(res, [{"id": 0, "name": "Berlin", "region": "Berlin, Germany", "lat": 52.52, "lon": 13.41}])
        s = await self.save({"weather": {"lat": 52.52, "lon": 13.41, "name": "Berlin", "region": "Berlin, Germany"}})
        self.assertEqual((s["weather"]["name"], s["weather"]["source"]), ("Berlin", "search"))
        s = await self.save({"weather": {"lat": 40.1, "lon": -3.2, "source": "device"}})
        self.assertEqual((s["weather"]["name"], s["weather"]["source"]), ("Current location", "device"))
        await self.save({"weather": {"lat": 400, "lon": 0, "name": "x"}}, status=400)

    async def test_markets_promise_no_key_and_go_through_a_provider_seam(self):
        """Q18: source still open. The desc says coming soon, no free key; the feed and the chart use the provider
        config names, so a new source is one class."""
        s = await self.state()
        desc = [m["desc"] for m in s["modules"] if m["id"] == "markets"][0]
        self.assertIn("coming soon", desc)
        self.assertNotIn("key", desc.lower())
        self.assertEqual(s["assistant"]["coming_soon"], [])        # Q19: W6 ships Ollama, OpenAI and Anthropic
        self.assertEqual(feeds.markets_provider({}).name, "yahoo")
        self.assertEqual(feeds.markets_provider({"markets_provider": "nope"}).name, "yahoo")
        calls = []

        class Stub(feeds.MarketsProvider):
            name = "stub"

            def quotes(self, symbols):
                calls.append(("quotes", [x["symbol"] for x in symbols]))
                return [{"symbol": x["symbol"], "label": x["symbol"], "price": 1.0, "pct": 0, "spark": []}
                        for x in symbols]

            def chart(self, sym, rng):
                calls.append(("chart", sym, rng))
                return {"symbol": sym, "points": [], "range": rng}
        with mock.patch.dict(feeds.MARKET_PROVIDERS, {"stub": Stub()}):
            self.app["cfg"]["markets_provider"] = "stub"
            self.app["settings"].apply({"markets": [{"symbol": "AAA", "label": "A"}]})
            await self.save({"modules": {"markets": True}})
            for _ in range(100):
                if calls:
                    break
                await asyncio.sleep(0.02)
            ws = await signed_in(self.c)
            await ws.send_json({"type": "chart", "symbol": "AAA", "range": "1M"})
            while (m := await ws.receive_json(timeout=3))["type"] != "chart":
                pass
            await ws.close()
        self.assertIn(("quotes", ["AAA"]), calls)
        self.assertIn(("chart", "AAA", "1M"), calls)
        self.assertEqual(m["symbol"], "AAA")

    def test_new_york_is_the_default_city(self):
        from statspad import settings
        self.assertEqual(settings.defaults({})["location"]["name"], "New York")
        example = json.loads(Path(server.__file__).with_name("config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["location"]["name"], "New York")

    async def test_cli_provider_needs_an_installed_cli(self):
        self.app["assistant"].exe, self.app["assistant"].codex = None, "C:/fake/codex.exe"
        await self.save({"assistant": {"provider": "cli", "cli": "claude"}}, status=400)
        s = await self.save({"assistant": {"provider": "cli", "cli": "codex"}})
        self.assertEqual(s["assistant"]["cli"], "codex")
        self.assertEqual(self.app["settings"].get("assistant", "engine"), "codex")

    async def test_autostart_and_finish(self):
        s = await self.save({"autostart": True})
        self.assertTrue(s["autostart"])
        self.assertTrue(self.app["onboard"].autostart.on)                   # the stand-in, never Task Scheduler
        r = await (await self.c.post("/setup/api/finish", json={"autostart": False}, headers=H)).json()
        self.assertTrue(r["ok"])
        self.assertFalse(self.app["onboard"].autostart.on)
        self.assertTrue(json.loads((self.data / "setup.json").read_text(encoding="utf-8"))["done"])
        self.assertEqual((await self.c.get("/", allow_redirects=False)).status, 200)


class PairingQR(unittest.TestCase):
    """The pages draw the QR from qr_rows at whole device pixels per module: it must be square, carry the same
    4-module quiet zone on every side, and be the very code segno made for the link."""

    def test_rows_are_the_code_with_an_equal_quiet_zone(self):
        import segno
        url = ("http://192.168.1.20:8790/p#t=AbCdEfGhIjKlMnOpQrStUv&a=192.168.1.20,10.0.0.25"
               "&n=desktop-4k2j9ab.local&id=0123456789abcdef")              # a full pairing link
        b = onboard.qr_body(url)
        rows, n = b["qr_rows"], b["qr_modules"]
        self.assertEqual(n, len(rows))
        self.assertTrue(all(len(r) == n and set(r) <= {"0", "1"} for r in rows))
        blank = "0" * n
        self.assertEqual(rows[:4], [blank] * 4)                      # top
        self.assertEqual(rows[-4:], [blank] * 4)                     # bottom
        self.assertTrue(all(r[:4] == "0000" and r[-4:] == "0000" for r in rows))   # left and right
        self.assertEqual(rows[4][4:11], "1111111")                   # the top-left finder starts right after it
        self.assertNotEqual(rows[4][3], "1")
        q = segno.make(url, error="m")
        q = q if q.version <= 7 else segno.make(url, error="l")
        self.assertLessEqual(q.version, 8)                           # small enough to scan from a 216 px tile
        want = ["".join("1" if v else "0" for v in r) for r in q.matrix_iter(scale=1, border=4)]
        self.assertEqual(rows, want)
        # the SVG fallback scales with its box: a viewBox, no fixed size
        svg = b["qr_svg"]
        self.assertIn('viewBox="0 0 %d %d"' % (n, n), svg)
        self.assertNotRegex(svg.split(">", 1)[0], r'\swidth=')


class Pairing(Base):
    async def test_setup_joins_the_live_offer_and_ends_it_when_it_closes(self):
        """Setup's Pair step and the app's pairing page show one offer, and the last view closing ends it."""
        a = await (await self.c.post("/setup/api/pair/start", json={"view": "setup-1", "fresh": False}, headers=H)).json()
        b = await (await self.c.post("/setup/api/pair/start", json={"view": "app-1", "fresh": False}, headers=H)).json()
        self.assertEqual((a["url"], a["code"], a["offer"]), (b["url"], b["code"], b["offer"]))
        c = await (await self.c.post("/setup/api/pair/start", json={"view": "app-1", "fresh": True}, headers=H)).json()
        pend = await (await self.c.get("/setup/api/pair/pending?view=setup-1&offer=" + a["offer"])).json()
        self.assertIsNone(pend["offer"])                                     # setup sees its link is gone...
        r = await (await self.c.post("/setup/api/pair/start", json={"view": "setup-1", "fresh": False}, headers=H)).json()
        self.assertEqual(r["offer"], c["offer"])                             # ...and moves to the new one
        pend = await (await self.c.get("/setup/api/pair/pending?view=setup-1&offer=" + c["offer"])).json()
        self.assertEqual(pend["offer"], c["offer"])
        self.assertEqual((await self.c.post("/setup/api/pair/stop", json={"view": "app-1"}, headers=H)).status, 200)
        late = await (await self.c.get("/setup/api/pair/pending?view=app-1&offer=" + c["offer"])).json()
        self.assertIsNone(late["offer"], "a late poll from the app after it left doesn't rejoin it")
        for view in ("setup-1", "app-1"):
            self.assertEqual((await self.c.post("/setup/api/pair/stop", json={"view": view}, headers=H)).status, 200)
        pend = await (await self.c.get("/setup/api/pair/pending")).json()
        self.assertEqual((pend["offer"], pend["live"]), (None, False))
        self.assertEqual(self.app["pairing"].submit(c["code"], "x", "192.168.1.40")[0], 403)

    async def test_pair_from_the_setup_page(self):
        st = await (await self.c.post("/setup/api/pair/start", json={}, headers=H)).json()
        self.assertRegex(st["code"], r"^\d{6}$")
        self.assertIn("<svg", st["qr_svg"])
        self.assertEqual(len(st["qr_rows"]), st["qr_modules"])
        self.assertRegex(st["url"], r"/p#t=[A-Za-z0-9_-]{22}&")              # the one-time link (the QR)
        self.assertNotIn(st["code"], st["url"])
        self.assertTrue(st["short"].endswith("/p") and not st["short"].startswith("http"))   # to type in
        self.assertIs(st["ask_first"], False)
        self.assertIs(st["approve"], False)                                  # made on the PC
        self.assertIs(st["first"], True)                                     # first run: the owner needs the click
        # during setup both reach the dashboard's pairing sheet, not the setup-code gate
        for path in (st["url"][st["url"].index("/", 8):].split("#")[0], "/" + st["short"].split("/", 1)[1]):
            r = await self.c.get(path, headers=LAN, allow_redirects=False)
            self.assertEqual(r.status, 200, "the pairing address must not redirect to /setup")
        pend = await (await self.c.get("/setup/api/pair/pending")).json()
        self.assertEqual((pend["live"], pend["joined"], pend["ask_first"]), (True, [], False))
        self.assertEqual((await self.c.get("/", headers=LAN, allow_redirects=False)).status, 302)
        status, body = self.app["pairing"].submit(st["code"], "Kitchen iPad", "192.168.1.40")
        pend = (await (await self.c.get("/setup/api/pair/pending")).json())["pending"]
        self.assertEqual([(q["name"], q["ip"], q["check"]) for q in pend], [("Kitchen iPad", "192.168.1.40",
                                                                              body["check"])])
        r = await (await self.c.post("/setup/api/pair/approve", json={"id": pend[0]["id"]}, headers=H)).json()
        self.assertEqual(r["screen"]["perms"], list(pairing.PERMS))          # the first screen in setup: owner
        got = self.app["pairing"].collect(body["request"])
        self.assertEqual(got["status"], "approved")
        s = await self.state()
        self.assertEqual([x["owner"] for x in s["screens"]], [True])
        # the next one gets the defaults, or what the user picked
        c2 = self.app["pairing"].new_code()["code"]
        self.app["pairing"].submit(c2, "Phone", "192.168.1.41")
        p2 = (await (await self.c.get("/setup/api/pair/pending")).json())["pending"][0]
        r = await (await self.c.post("/setup/api/pair/approve", json={"id": p2["id"]}, headers=H)).json()
        self.assertEqual(r["screen"]["perms"], ["view", "media"])
        s = await (await self.c.post("/setup/api/screens/perms", json={"id": r["screen"]["id"],
                                                                        "perms": ["view", "remote"]},
                                     headers=H)).json()
        self.assertEqual([x["perms"] for x in s["screens"]][1], ["view", "remote"])
        # an offer from `statspad pair view remote macros`: setup shows and grants those
        c4 = self.app["pairing"].new_code(view="cli", perms=["view", "remote", "macros"])["code"]
        self.app["pairing"].submit(c4, "Tablet", "192.168.1.42")
        p4 = (await (await self.c.get("/setup/api/pair/pending")).json())["pending"][0]
        self.assertEqual(p4["perms"], ["view", "remote", "macros"])
        r = await (await self.c.post("/setup/api/pair/approve", json={"id": p4["id"]}, headers=H)).json()
        self.assertEqual(r["screen"]["perms"], ["view", "remote", "macros"])
        self.assertEqual(self.app["pairing"].decided[-1]["screen"]["id"], r["screen"]["id"])   # the CLI hears it
        # decline
        c3 = self.app["pairing"].new_code()["code"]
        _, b3 = self.app["pairing"].submit(c3, "Stranger", "192.168.1.99")
        p3 = (await (await self.c.get("/setup/api/pair/pending")).json())["pending"][0]
        await self.c.post("/setup/api/pair/decline", json={"id": p3["id"]}, headers=H)
        self.assertEqual(self.app["pairing"].collect(b3["request"])["status"], "denied")
        r = await self.c.post("/setup/api/pair/approve", json={"id": "nope"}, headers=H)
        self.assertEqual(r.status, 404)

    async def test_link_pairing_notice_undo_and_ask_first(self):
        p = self.app["pairing"]

        def by_link(name, ip):
            token, n = p.new_code()["token"], "ab" * 16
            return p.submit_link(n, pairing.hmac_hex(token, "link|" + n), name, ip)[1]

        # ask-first is off: the screen joins at once and stays listed until OK or Undo
        a = by_link("Pixel 8", "192.168.1.52")
        b = by_link("Tab S9", "192.168.1.53")
        self.assertEqual((a["status"], b["status"]), ("approved", "approved"))
        pend = await (await self.c.get("/setup/api/pair/pending")).json()
        self.assertEqual([(j["name"], j["ip"]) for j in pend["joined"]], [("Tab S9", "192.168.1.53"),
                                                                           ("Pixel 8", "192.168.1.52")])
        self.assertIs(pend["live"], False)                                   # used: the page makes a fresh one
        r = await (await self.c.post("/setup/api/pair/dismiss", json={"id": b["screen"]["id"]}, headers=H)).json()
        self.assertEqual([j["id"] for j in r["joined"]], [a["screen"]["id"]])
        self.assertIn(b["screen"]["id"], p.screens)                          # OK keeps it
        r = await (await self.c.post("/setup/api/pair/dismiss", json={"id": a["screen"]["id"], "undo": True},
                                     headers=H)).json()
        self.assertEqual(r["joined"], [])
        self.assertNotIn(a["screen"]["id"], p.screens)                       # Undo unpairs it
        r = await self.c.post("/setup/api/pair/dismiss", json={"id": b["screen"]["id"], "undo": True}, headers=H)
        self.assertEqual(r.status, 404)                                      # only a screen still in the notice
        # "Ask me before a new device joins": on, a link waits for Approve
        r = await self.c.post("/setup/api/pair/ask", json={"on": "yes"}, headers=H)
        self.assertEqual(r.status, 400)
        r = await (await self.c.post("/setup/api/pair/ask", json={"on": True}, headers=H)).json()
        self.assertIs(r["ask_first"], True)
        self.assertEqual(by_link("Stranger", "192.168.1.99")["status"], "pending")
        await self.c.post("/setup/api/pair/ask", json={"on": False}, headers=H)
        self.assertIs((await (await self.c.get("/setup/api/pair/pending")).json())["ask_first"], False)

    async def test_an_admin_session_cant_drop_its_own_admin(self):
        key, sid = pair(self.app, ["view", "admin"])
        n = (await (await self.c.get("/setup/api/challenge", headers=LAN)).json())["n"]
        await self.c.post("/setup/api/signin", headers=dict(H, **LAN),
                          json={"sid": sid, "n": n, "mac": pairing.hmac_hex(key, "setup|" + n)})
        r = await self.c.post("/setup/api/screens/perms", json={"id": sid, "perms": ["view"]}, headers=dict(H, **LAN))
        self.assertEqual((r.status, (await r.json())["error"]), (400, "own_admin"))

    @WINDOWS_FEATURES
    async def test_dashboard_screens_get_new_buttons_live(self):
        self.app["onboard"].finish()
        ws = await signed_in(self.c)
        self.assertEqual((await ws.receive_json(timeout=3))["type"], "hello")
        await self.save({"macros": ["lock"]}, {"X-Statspad-Admin": self.app["admin_key"]})   # after setup: the key
        while True:
            m = await ws.receive_json(timeout=3)
            if m["type"] == "hello":
                break
        self.assertEqual([b["id"] for b in m["buttons"]], ["lock"] + (["mine"] if macros.here() == "win" else []))
        await ws.close()


class Browser(unittest.TestCase):
    def test_browser_opens_only_for_a_person_at_a_terminal(self):
        with mock.patch.dict(os.environ, {"STATSPAD_NO_BROWSER": "1"}):
            self.assertFalse(onboard.may_open_browser())
        with mock.patch.dict(os.environ, {"STATSPAD_NO_BROWSER": "", "CI": ""}), \
                mock.patch("sys.stdin") as i, mock.patch("sys.stdout") as o:
            i.isatty.return_value = o.isatty.return_value = False
            self.assertFalse(onboard.may_open_browser())                     # supervisor, agents, pipes
            i.isatty.return_value = o.isatty.return_value = True
            self.assertTrue(onboard.may_open_browser())

    def test_statspad_setup_opens_a_one_time_link(self):
        from statspad import cli
        url = "http://127.0.0.1:8790/setup/open?t=abc"
        with mock.patch.object(cli, "api", return_value={"url": url, "expires_in": 120}) as api, \
                mock.patch.object(onboard, "may_open_browser", return_value=False), \
                mock.patch("webbrowser.open") as wb, mock.patch("builtins.print") as out:
            self.assertEqual(cli.main(["setup"]), 0)
        api.assert_called_once_with("POST", "/pc/api/setup/link")
        wb.assert_not_called()                                               # no terminal: printed, never opened
        self.assertIn(url, out.call_args[0][0])
        with mock.patch.object(cli, "api", return_value={"url": url, "expires_in": 120}), \
                mock.patch.object(onboard, "may_open_browser", return_value=True), \
                mock.patch("webbrowser.open") as wb, mock.patch("builtins.print"):
            self.assertEqual(cli.main(["setup"]), 0)
        wb.assert_called_once_with(url)

    def test_no_browser_flag(self):
        from statspad import cli
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("STATSPAD_NO_BROWSER", None)
            self.assertEqual(cli.take_options(["run", "--no-browser"]), ["run"])
            self.assertEqual(os.environ.get("STATSPAD_NO_BROWSER"), "1")


if __name__ == "__main__":
    unittest.main()
