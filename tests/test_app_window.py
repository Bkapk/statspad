# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC's own app page (statspad/app_window.py): the owner token from the tray, the one-time /app/open link that
setup's Finish and the CLI hand this PC's browser, that screens on the network get nothing new, the page's API, and
Health (statspad/health.py). No network, no real firewall, no real folder window."""
import asyncio
import base64
import hashlib
import json
import os
import re
import subprocess
import time
import unittest
from unittest import mock

import aiohttp

from statspad import app_window, health, modules, onboard, pairing, platform
from statspad.platform import demo as demo_platform
from statspad.platform import windows
from tests.helpers import pair
from tests.test_setup import LAN, H, Base

TOKEN = "X-Statspad-Owner"
SES = onboard.SESSION_HEADER


class AppBase(Base):
    async def finish_setup(self):
        r = await self.c.post("/setup/api/finish", json={}, headers=H)      # loopback, before setup is done: local
        self.assertEqual(r.status, 200)
        return await r.json()

    async def owner_session(self, token=None, headers=None):
        """Trade the owner token; on success, send the session header from then on, as the page does."""
        hd = {TOKEN: token if token is not None else self.app["owner_token"]}
        r = await self.c.post("/app/api/session", headers=dict(hd, **(headers or {})))
        if r.status == 200:
            self.use((await r.json())["session"])
        return r

    def use(self, tok):
        """The page's X-Statspad-Session on every request from now on (None: stop sending it)."""
        h = self.c.session._default_headers
        if tok is None:
            h.pop(SES, None)
        else:
            h[SES] = tok

    async def open_link(self, path, go=None):
        """Follow a one-time link like the browser: a 302 to #s=<token>, no cookie; then use the token."""
        r = await self.c.get(path, allow_redirects=False)
        self.assertEqual(r.status, 302, await r.text())
        m = re.fullmatch(r"/app#s=([A-Za-z0-9_-]{32})" + ("&go=" + go if go else ""), r.headers["Location"])
        self.assertTrue(m, r.headers["Location"])
        self.assertNotIn("Set-Cookie", r.headers)
        self.assertEqual((r.headers["Referrer-Policy"], r.headers["Cache-Control"]), ("no-referrer", "no-store"))
        self.use(m.group(1))
        return m.group(1)


class OwnerToken(AppBase):
    async def test_the_token_is_per_run_and_long(self):
        t = self.app["owner_token"]
        self.assertEqual(len(t), 64)
        self.assertTrue(all(c in "0123456789abcdef" for c in t))
        self.assertTrue(app_window.owner_url(self.app, 8790).startswith("http://127.0.0.1:8790/app#owner="))

    async def test_no_token_is_401(self):
        await self.finish_setup()
        r = await self.c.post("/app/api/session")
        self.assertEqual((r.status, (await r.json())["error"]), (401, "bad_token"))
        self.assertNotIn("Set-Cookie", r.headers)

    async def test_a_wrong_token_is_401(self):
        await self.finish_setup()
        for bad in ("0" * 64, self.app["owner_token"][:-1], self.app["owner_token"] + "0", "é" * 64):
            r = await self.owner_session(bad)
            self.assertEqual(r.status, 401, bad)
        self.assertEqual((await self.c.get("/app/api/overview")).status, 401)

    async def test_a_valid_token_from_the_network_is_refused(self):
        await self.finish_setup()
        r = await self.owner_session(headers=LAN)
        self.assertEqual((r.status, (await r.json())["error"]), (403, "pc_only"))
        # this PC's loopback, but a LAN Host (a page on another origin, DNS rebinding): refused as well
        r = await self.owner_session(headers={"Host": "192.168.1.2:8790"})
        self.assertEqual(r.status, 403)
        self.assertEqual(self.app["onboard"].sessions, {})

    async def test_the_right_token_from_this_pc_opens_a_local_session(self):
        await self.finish_setup()
        self.assertEqual((await self.c.get("/app/api/overview")).status, 401)   # loopback alone: nothing
        r = await self.owner_session()
        self.assertEqual(r.status, 200)
        self.assertNotIn("Set-Cookie", r.headers)                               # never a cookie
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        tok = (await r.json())["session"]
        self.assertRegex(tok, r"^[A-Za-z0-9_-]{32}$")
        o = await (await self.c.get("/app/api/overview")).json()
        self.assertEqual((o["name"], o["running"], o["setup_done"]), (self.app["pairing"].device["name"], True, True))
        self.assertEqual((await self.state())["session"], "local")              # the setup API too, by the header
        # the same header from the network counts for nothing
        self.assertIn((await self.c.get("/app/api/overview", headers=LAN)).status, (401, 403))
        # nor from this PC with a LAN Host (another origin, DNS rebinding)
        self.assertIn((await self.c.get("/app/api/overview", headers={"Host": "192.168.1.2:8790"})).status,
                      (401, 403))

    async def test_a_cookie_with_no_header_is_401(self):
        """Browsers send 127.0.0.1's cookies to every port, where another Windows account may listen and
        replay them. So a local session never counts from a cookie, under any name, on any path."""
        await self.finish_setup()
        tok = (await (await self.owner_session()).json())["session"]
        self.use(None)
        for name in ("sp_setup", "sp_app"):
            self.c.session.cookie_jar.clear()
            self.c.session.cookie_jar.update_cookies({name: tok})
            self.assertEqual((await self.c.get("/app/api/overview")).status, 401, name)
            self.assertNotIn("session", await self.state())
            r = await self.c.post("/setup/api/save", json={"name": "x"}, headers=H)
            self.assertEqual(r.status, 401, name)
        self.c.session.cookie_jar.clear()
        self.use(tok)                                                           # the header alone: works
        self.assertEqual((await self.c.get("/app/api/overview")).status, 200)

    async def test_a_cookie_from_another_port_is_401(self):
        """What a listener on another loopback port would get from the browser and replay: no Statspad answer sets a
        cookie for this PC any more, and a session value replayed as a cookie (with or without the screens' name)
        opens nothing, here or on the setup API."""
        await self.finish_setup()
        r = await self.owner_session()
        self.assertEqual(len(r.cookies), 0)
        link = await (await self.c.post("/pc/api/setup/link", json={"page": "app"},
                                        headers={"X-Statspad-Admin": self.app["admin_key"]})).json()
        stolen = await self.open_link(link["url"][link["url"].index("/app/open"):])
        self.assertEqual(len(self.c.session.cookie_jar), 0)                     # nothing for other ports to get
        self.use(None)
        # the replay: another client, from loopback, with the value as a cookie under both names
        jar = {"Cookie": "sp_setup=%s; sp_app=%s" % (stolen, stolen)}
        async with aiohttp.ClientSession() as other:
            for path in ("/app/api/overview", "/app/api/devices"):
                async with other.get(self.c.make_url(path), headers=jar) as r:
                    self.assertEqual(r.status, 401, path)
            async with other.get(self.c.make_url("/setup/api/state"), headers=jar) as r:
                self.assertNotIn("session", await r.json())
            async with other.get(self.c.make_url("/app/api/overview"), headers={SES: stolen}) as r:
                self.assertEqual(r.status, 200)                                 # the header is the credential

    async def test_wrong_or_foreign_headers_are_401(self):
        await self.finish_setup()
        await self.owner_session()
        for bad in ("", "x", "A" * 32, "é" * 32):
            r = await self.c.get("/app/api/overview", headers={SES: bad})
            self.assertEqual(r.status, 401, bad)
        # a screen's setup session sent as the header is not this PC
        from aiohttp import web
        key, sid = pair(self.app, ["view", "admin"])
        scr = self.app["onboard"].open_session(web.Response(), "admin", sid, "127.0.0.1")
        self.assertEqual((await self.c.get("/app/api/overview", headers={SES: scr})).status, 401)
        self.assertNotIn("session", await self.state({SES: scr}))

    async def test_the_session_ends_after_its_time(self):
        """8 h at most, used or not; and 30 min without a request."""
        await self.finish_setup()
        ob, now = self.app["onboard"], [1000.0]
        ob.clock = lambda: now[0]
        await self.owner_session()
        start = now[0]
        while now[0] + onboard.LOCAL_IDLE - 1 < start + onboard.APP_TTL:
            now[0] += onboard.LOCAL_IDLE - 1                                     # kept busy: stays open
            self.assertEqual((await self.c.get("/app/api/overview")).status, 200, now[0] - start)
        now[0] = start + onboard.APP_TTL
        self.assertEqual((await self.c.get("/app/api/overview")).status, 401)   # the cap
        await self.owner_session()                                              # the tray window: signs in again
        self.assertEqual((await self.c.get("/app/api/overview")).status, 200)
        now[0] += onboard.LOCAL_IDLE
        self.assertEqual((await self.c.get("/app/api/overview")).status, 401)   # idle
        self.assertEqual(ob.sessions, {})

    async def test_screens_on_the_network_get_nothing_here(self):
        await self.finish_setup()
        self.assertEqual((await self.c.get("/app", headers=LAN)).status, 403)
        self.assertEqual((await self.c.get("/app/open?t=x", headers=LAN, allow_redirects=False)).status, 403)
        for path in ("/app/api/overview", "/app/api/devices", "/app/api/health"):
            self.assertIn((await self.c.get(path, headers=LAN)).status, (401, 403), path)
        # even a screen's admin session (signed in on the setup page) is not the PC
        ob = self.app["onboard"]
        key, sid = pair(self.app, ["view", "admin"])
        from aiohttp import web
        resp = web.Response()
        ob.open_session(resp, "admin", sid, "192.168.1.50")
        self.c.session.cookie_jar.update_cookies({"sp_setup": resp.cookies["sp_setup"].value})
        r = await self.c.get("/app/api/devices", headers=LAN)
        self.assertEqual((r.status, (await r.json())["error"]), (403, "pc_only"))
        r = await self.c.post("/app/api/devices/unpair", json={"id": sid}, headers=dict(H, **LAN))
        self.assertEqual(r.status, 403)
        self.assertIn(sid, self.app["pairing"].screens)

    async def test_the_page_itself_is_only_for_this_pc(self):
        r = await self.c.get("/app")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertIn("<html", (await r.text()).lower())
        self.assertEqual((await self.c.get("/app", headers={"Host": "evil.example:8790"})).status, 403)

    async def test_the_page_has_a_strict_csp(self):
        """The one inline script and style by hash, the API on this origin, nothing else."""
        r = await self.c.get("/app")
        html = (await r.read()).replace(b"\r\n", b"\n")   # as page_csp: browsers hash LF (a CRLF checkout too)
        csp = dict(p.strip().split(" ", 1) for p in r.headers["Content-Security-Policy"].split(";"))
        for tag in (b"script", b"style"):
            blocks = re.findall(rb"<%s>(.*?)</%s>" % (tag, tag), html, re.S)
            self.assertTrue(blocks, tag)
            want = {"'sha256-%s'" % base64.b64encode(hashlib.sha256(b).digest()).decode() for b in blocks}
            self.assertEqual(set(csp[tag.decode() + "-src"].split()), want)
        # web/grid.js is inline: no script file, so the policy names no host
        self.assertEqual(re.findall(rb"<script src", html), [])
        self.assertIn(b"function pack(", html)
        self.assertNotIn("http", r.headers["Content-Security-Policy"])
        for k, v in (("default-src", "'none'"), ("connect-src", "'self'"), ("base-uri", "'none'"),
                     ("form-action", "'none'"), ("frame-ancestors", "'none'"), ("img-src", "'self' data:")):
            self.assertEqual(csp[k], v)
        self.assertNotIn("unsafe", r.headers["Content-Security-Policy"])
        # no inline handlers or style attributes, which the hashes don't allow
        self.assertIsNone(re.search(rb"<[^>]+\s(on[a-z]+|style)\s*=", html))

    async def test_the_page_works_on_ipv6_loopback(self):
        """CSP has no IPv6 host sources; on [::1] the page's scripts are all inline, by hash."""
        for host in ("[::1]:8790", "127.0.0.1:8790", "localhost:8790"):
            r = await self.c.get("/app", headers={"Host": host})
            self.assertEqual(r.status, 200, host)
            html, csp = await r.read(), r.headers["Content-Security-Policy"]
            self.assertNotIn(b"<script src", html)
            self.assertIn(b"function pack(", html)
            self.assertNotIn("http", csp)
            self.assertNotIn("::1", csp)
            for m in re.findall(rb"<script>(.*?)</script>", html, re.S):
                self.assertIn("'sha256-%s'" % base64.b64encode(hashlib.sha256(m).digest()).decode(), csp)

    def test_grid_js_is_put_inline_and_hashed(self):
        f, g = self.data / "app.html", self.data / "grid.js"
        f.write_bytes(b'<style>a{}</style><script src="/grid.js"></script><script>1</script>')
        g.write_bytes(b"function pack() {}\r\n")
        html, csp = app_window.page_built(f)
        self.assertEqual(html, b"<style>a{}</style><script>\nfunction pack() {}\n</script><script>1</script>")
        self.assertIn("'sha256-%s'" % base64.b64encode(hashlib.sha256(b"\nfunction pack() {}\n").digest()).decode(), csp)
        g.write_bytes(b"function pack() {} // 2\n")                    # a changed grid.js: a new page and policy
        self.assertIn(b"// 2", app_window.page_built(f)[0])
        g.write_bytes(b"var s = '</script>';")
        with self.assertRaises(ValueError):
            app_window.page_built(f)
        g.write_bytes(b"var s = '<!--';")                               # would change how the block is read (I-B7)
        with self.assertRaises(ValueError):
            app_window.page_built(f)
        g.write_bytes(b"function pack() {}\rvar b = 1;\r")              # a lone CR: LF, as the browser hashes it (I-B5)
        html, csp = app_window.page_built(f)
        self.assertNotIn(b"\r", html)
        self.assertIn("'sha256-%s'" % base64.b64encode(hashlib.sha256(b"\nfunction pack() {}\nvar b = 1;\n").digest()).decode(), csp)

    def test_a_changed_page_gets_a_new_policy(self):
        f = self.data / "app.html"
        f.write_bytes(b"<style>a{}</style><script>1</script>")
        one = app_window.page_csp(f)
        f.write_bytes(b"<style>a{}</style><script>2;</script>")
        two = app_window.page_csp(f)
        self.assertNotEqual(one, two)
        self.assertIn("'sha256-%s'" % base64.b64encode(hashlib.sha256(b"2;").digest()).decode(), two)

    def test_a_crlf_page_is_hashed_as_the_browser_sees_it(self):
        """A CRLF copy of app.html (Windows checkout): the hashes are those of the LF blocks."""
        f = self.data / "app.html"
        f.write_bytes(b"<style>\r\na{}\r\n</style><script>\r\nvar a = 1;\r\n</script>")
        csp = app_window.page_csp(f)
        for b in (b"\na{}\n", b"\nvar a = 1;\n"):
            self.assertIn("'sha256-%s'" % base64.b64encode(hashlib.sha256(b).digest()).decode(), csp)
        self.assertNotIn("'sha256-%s'" % base64.b64encode(hashlib.sha256(b"\r\nvar a = 1;\r\n").digest()).decode(), csp)
        f.write_bytes(b"<p>no script</p>")
        self.assertIn("script-src 'none'", app_window.page_csp(f))
        f.write_bytes(b"<script>\r\n3;\r\n</script>")                     # a CRLF checkout: hashed as the browser sees it
        self.assertIn("'sha256-%s'" % base64.b64encode(hashlib.sha256(b"\n3;\n").digest()).decode(),
                      app_window.page_csp(f))
        f.write_bytes(b"<script>\r4;\r\n5;</script>")                    # a lone CR is a line end too
        self.assertIn("'sha256-%s'" % base64.b64encode(hashlib.sha256(b"\n4;\n5;").digest()).decode(),
                      app_window.page_csp(f))

    async def test_posts_need_the_setup_header(self):
        await self.finish_setup()
        await self.owner_session()
        key, sid = pair(self.app, ["view"])
        r = await self.c.post("/app/api/devices/unpair", json={"id": sid})           # no X-Statspad-Setup
        self.assertEqual(r.status, 403)
        self.assertIn(sid, self.app["pairing"].screens)


class OneTimeLink(AppBase):
    async def test_finish_on_this_pc_goes_to_the_app_page(self):
        """The bug: Finish sent this PC's browser to the screen dashboard, which asked for a pairing code."""
        fin = await self.finish_setup()
        self.assertTrue(fin["app_url"].startswith("/app/open?t="))
        self.assertIn("dashboard_url", fin)                                    # the screens' address, still shown
        await self.open_link(fin["app_url"])
        o = await (await self.c.get("/app/api/overview")).json()
        self.assertTrue(o["setup_done"])
        # once only
        self.use(None)
        self.assertEqual((await self.c.get(fin["app_url"], allow_redirects=False)).status, 403)
        self.assertEqual((await self.c.get("/app/api/overview")).status, 401)

    async def test_finish_open_in_browser_instead(self):
        """Setup's secondary action: the server opens this PC's browser at a fresh one-time /app/open link (from the
        tray's window, which can't open the browser itself); with no browser it hands the link back."""
        with mock.patch("webbrowser.open", return_value=True) as wb, \
                mock.patch.dict(os.environ, {"STATSPAD_NO_BROWSER": "", "CI": ""}):
            fin = await (await self.c.post("/setup/api/finish", json={"browser": True}, headers=H)).json()
        self.assertTrue(fin["browser"]["opened"])
        wb.assert_called_once_with(fin["browser"]["url"])
        self.assertNotEqual(fin["browser"]["url"].split("t=")[1], fin["app_url"].split("t=")[1])
        await self.open_link(fin["browser"]["url"][fin["browser"]["url"].index("/app/open"):])
        with mock.patch("webbrowser.open") as wb, mock.patch.dict(os.environ, {"STATSPAD_NO_BROWSER": "1"}):
            r = await self.c.post("/setup/api/finish", json={"browser": True}, headers=H)   # via the session above
        self.assertFalse((await r.json())["browser"]["opened"])
        wb.assert_not_called()

    async def test_finish_from_a_screen_gets_no_app_link(self):
        ob = self.app["onboard"]
        code = ob.new_code()
        r = await self.c.post("/setup/api/unlock", json={"code": code, "name": "Tablet"}, headers=dict(H, **LAN))
        self.assertEqual(r.status, 200)
        with mock.patch("webbrowser.open") as wb:
            fin = await (await self.c.post("/setup/api/finish", json={"browser": True},
                                           headers=dict(H, **LAN))).json()
        wb.assert_not_called()
        self.assertTrue(fin["ok"])
        self.assertNotIn("app_url", fin)
        self.assertNotIn("browser", fin)
        self.assertEqual(ob.links, {})

    async def test_a_link_works_only_at_its_own_page_and_not_from_the_network(self):
        await self.finish_setup()
        ob = self.app["onboard"]
        t = ob.new_link()                                                       # a setup link
        self.assertEqual((await self.c.get("/app/open?t=" + t, allow_redirects=False)).status, 403)
        t = ob.new_link("app")
        self.assertEqual((await self.c.get("/setup/open?t=" + t, allow_redirects=False)).status, 403)
        t = ob.new_link("app")
        self.assertEqual((await self.c.get("/app/open?t=" + t, headers=LAN, allow_redirects=False)).status, 403)
        self.assertEqual((await self.c.get("/app/open?t=" + t, allow_redirects=False)).status, 403)  # spent
        self.assertEqual((await self.c.get("/app/open", allow_redirects=False)).status, 403)
        now = [5000.0]
        ob.clock = lambda: now[0]
        t = ob.new_link("app")
        now[0] += onboard.LINK_TTL + 1
        self.assertEqual((await self.c.get("/app/open?t=" + t, allow_redirects=False)).status, 403)  # expired
        t = ob.new_link("app")
        await self.open_link("/app/open?t=%s&n=pair" % t, go="pair")

    async def test_the_cli_gets_an_app_link_with_the_admin_key(self):
        await self.finish_setup()
        self.assertEqual((await self.c.post("/pc/api/setup/link", json={"page": "app"})).status, 403)
        adm = {"X-Statspad-Admin": self.app["admin_key"]}
        link = await (await self.c.post("/pc/api/setup/link", json={"page": "app"}, headers=adm)).json()
        self.assertIn("/app/open?t=", link["url"])
        await self.open_link(link["url"][link["url"].index("/app/open"):])
        self.assertEqual((await self.c.get("/app/api/overview")).status, 200)
        link = await (await self.c.post("/pc/api/setup/link", headers=adm)).json()     # still /setup by default
        self.assertIn("/setup/open?t=", link["url"])

    async def test_open_in_browser_makes_a_fresh_link(self):
        await self.finish_setup()
        await self.owner_session()
        with mock.patch("webbrowser.open") as wb, mock.patch.dict(os.environ, {"STATSPAD_NO_BROWSER": "1"}):
            b = await (await self.c.post("/app/api/browser", json={}, headers=H)).json()
        self.assertFalse(b["opened"])                                           # agents, CI: only the link
        wb.assert_not_called()
        with mock.patch("webbrowser.open", return_value=True) as wb, \
                mock.patch.dict(os.environ, {"STATSPAD_NO_BROWSER": "", "CI": ""}):
            b = await (await self.c.post("/app/api/browser", json={}, headers=H)).json()
        self.assertTrue(b["opened"])
        wb.assert_called_once_with(b["url"])
        self.assertTrue(b["url"].startswith("http://127.0.0.1:"))
        self.assertIn("/app/open?t=", b["url"])
        self.use(None)
        await self.open_link(b["url"][b["url"].index("/app/open"):])


class PageApi(AppBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.finish_setup()
        self.assertEqual((await self.owner_session()).status, 200)

    async def post(self, path, body, status=200):
        r = await self.c.post(path, json=body, headers=H)
        self.assertEqual(r.status, status, await r.text())
        return await r.json()

    async def test_devices_rename_permissions_unpair_and_the_owner(self):
        k1, a = pair(self.app, ["view", "admin"], name="Tablet")
        k2, b = pair(self.app, ["view"], name="Phone")
        ob = self.app["onboard"]
        ob.state.owner = a
        d = await (await self.c.get("/app/api/devices")).json()
        by = {s["id"]: s for s in d["devices"]}
        self.assertEqual((by[a]["owner"], by[b]["owner"], d["owner"]), (True, False, a))
        self.assertEqual((by[a]["online"], d["online"]), (False, 0))
        self.app["demo_online"] = [b]
        d = await (await self.c.get("/app/api/devices")).json()
        self.assertEqual(d["online"], 1)
        d = await self.post("/app/api/devices/rename", {"id": b, "name": "Kitchen"})
        self.assertEqual({s["id"]: s["name"] for s in d["devices"]}[b], "Kitchen")
        d = await self.post("/app/api/devices/perms", {"id": b, "perms": ["view", "media"]})
        self.assertEqual(sorted({s["id"]: s["perms"] for s in d["devices"]}[b]), ["media", "view"])
        r = await self.c.post("/app/api/devices/rename", json={"id": "nope", "name": "x"}, headers=H)
        self.assertGreaterEqual(r.status, 400)
        d = await self.post("/app/api/devices/unpair", {"id": a})
        self.assertNotIn(a, self.app["pairing"].screens)
        self.assertIsNone(ob.state.owner)
        self.assertIsNone(d["owner"])

    async def screen(self):
        """A paired screen on the dashboard's socket, signed in, its first hello read."""
        key, sid = pair(self.app, ["view"], name="Tablet")
        ws = await self.c.ws_connect("/ws", headers=LAN)
        ch = await ws.receive_json(timeout=3)
        await ws.send_json({"type": "auth", "sid": sid, "mac": pairing.hmac_hex(key, "auth|" + ch["n"])})
        self.assertTrue((await ws.receive_json(timeout=3))["ok"])
        return ws

    async def next_hello(self, ws):
        while True:
            m = await ws.receive_json(timeout=3)
            if m.get("type") == "hello":
                return m

    async def test_modules_list_is_setups(self):
        d = await (await self.c.get("/app/api/modules")).json()
        self.assertEqual([m["id"] for m in d["modules"]], modules.IDS)
        self.assertEqual(d["modules"], (await self.state())["modules"])        # setup's step 2, the same rows
        for m in d["modules"]:
            self.assertEqual(set(m), {"id", "name", "desc", "on", "supported", "reason"})
        on = {m["id"]: m for m in d["modules"]}
        self.assertEqual((on["markets"]["on"], on["weather"]["on"]), (False, True))
        self.assertEqual((on["battery"]["supported"], on["battery"]["reason"]), (False, "Turned off in config.json"))

    async def test_turning_modules_on_and_off_after_setup_reaches_the_screens_live(self):
        ws = await self.screen()
        while True:                                     # drain what the screen got on connect (its first hello too)
            try:
                await ws.receive_json(timeout=0.3)
            except asyncio.TimeoutError:
                break
        d = await self.post("/app/api/modules", {"modules": {"markets": True, "clock": False}})
        on = {m["id"]: m["on"] for m in d["modules"]}
        self.assertEqual((d["ok"], on["markets"], on["clock"]), (True, True, False))
        self.assertIn("markets", self.app["settings"].get("pages"))
        self.assertNotIn("clock", self.app["settings"].get("pages"))
        h = await self.next_hello(ws)                   # the paired screen's Home and pages change now, no re-pairing
        self.assertIn("markets", h["pages"])
        self.assertNotIn("clock", h["pages"])
        self.assertIn("clock", h["hidden"]["pages"])
        self.assertTrue({m["id"]: m["on"] for m in h["modules"]}["markets"])
        self.assertFalse(ws.closed)
        await ws.close()
        st = json.loads((self.data / "setup.json").read_text(encoding="utf-8"))
        self.assertEqual((st["modules"]["markets"], st["modules"]["clock"]), (True, False))

    async def test_a_module_turned_off_stops_its_background_work(self):
        await self.post("/app/api/modules", {"modules": {"uptime": True}})
        task = self.app["jobs"]["uptime"]
        self.assertFalse(task.done())
        await self.post("/app/api/modules", {"modules": {"uptime": False}})
        self.assertNotIn("uptime", self.app["jobs"])
        await asyncio.sleep(0)
        self.assertTrue(task.cancelled())
        self.assertNotIn("uptime", self.app["state"]["msg"])          # a screen that connects later gets nothing

    async def test_toggling_one_module_leaves_tiles_the_user_removed_removed(self):
        """Only a module just turned on brings its pages and tiles back."""
        s = self.app["settings"]
        tiles = lambda: [t["id"] for t in s.get("home")]                       # noqa: E731
        await self.post("/app/api/modules", {"modules": {"uptime": True}})
        self.assertIn("uptime", tiles())                                       # turned on: its tile comes
        s.apply({"home": [t for t in s.get("home") if t["id"] not in ("uptime", "weather")]})
        s.apply({"pages": [p for p in s.get("pages") if p != "weather"]})
        mine = tiles()
        await self.post("/app/api/modules", {"modules": {"markets": True}})
        self.assertNotIn("uptime", tiles())
        self.assertNotIn("weather", tiles())
        self.assertNotIn("weather", s.get("pages"))
        self.assertIn("markets", tiles())                                       # the one just turned on is added
        await self.post("/app/api/modules", {"modules": {"markets": False, "clock": False}})
        await self.post("/app/api/modules", {"modules": {"clock": True}})
        self.assertEqual(tiles(), [t for t in mine if t != "markets"])          # back to the user's own Home
        await self.post("/app/api/modules", {"modules": {"uptime": False}})
        await self.post("/app/api/modules", {"modules": {"uptime": True}})
        self.assertIn("uptime", tiles())                                       # off then on again: it comes back

    async def test_modules_changes_that_are_refused(self):
        before = (await (await self.c.get("/app/api/modules")).json())["modules"]
        for body, err in (({"modules": {"nope": True}}, "bad_modules"),
                          ({"modules": {"markets": "yes"}}, "bad_modules"),
                          ({"modules": {"markets": True}, "name": "x"}, "bad_modules"),
                          ({}, "bad_modules"),
                          ({"modules": {"markets": True, "battery": True}}, "unsupported")):   # off in config.json
            d = await self.post("/app/api/modules", body, status=400)
            self.assertEqual(d["error"], err, body)
        self.assertEqual((await (await self.c.get("/app/api/modules")).json())["modules"], before)   # nothing changed
        r = await self.c.post("/app/api/modules", json={"modules": {"markets": True}})              # no CSRF header
        self.assertEqual(r.status, 403)
        self.use(None)                                                                            # no session
        self.assertEqual((await self.c.get("/app/api/modules")).status, 401)
        r = await self.c.post("/app/api/modules", json={"modules": {"markets": True}}, headers=H)
        self.assertEqual(r.status, 401)
        r = await self.c.post("/app/api/modules", json={"modules": {"markets": True}}, headers=dict(H, **LAN))
        self.assertIn(r.status, (401, 403))
        self.assertFalse(self.app["onboard"].module_on("markets"))

    async def test_overview(self):
        o = await (await self.c.get("/app/api/overview")).json()
        for k in ("version", "port", "lan_url", "updates", "data_dir", "paired", "online", "tray"):
            self.assertIn(k, o)
        self.assertEqual(o["data_dir"], str(self.data))
        self.assertFalse(o["tray"])

    async def test_port_reset(self):
        cfg = self.data / "config.json"
        cfg.write_text('{"port": 8793}', encoding="utf-8")
        r = await self.post("/app/api/port/reset", {})
        self.assertEqual((r["forgot"], r["restart"]), (8793, True))
        self.assertNotIn('"port"', cfg.read_text(encoding="utf-8"))
        self.assertIsNone((await self.post("/app/api/port/reset", {}))["forgot"])

    async def test_open_folder_goes_through_the_platform_adapter(self):
        demo_platform.CALLS.clear()
        with mock.patch.object(platform, "features", return_value=demo_platform), mock.patch("builtins.print"):
            r = await self.post("/app/api/folder", {})
        self.assertEqual(r["path"], str(self.data))
        self.assertEqual(demo_platform.CALLS, ["show the data folder"])
        broken = mock.Mock(open_folder=mock.Mock(side_effect=OSError("no Explorer")))
        with mock.patch.object(platform, "features", return_value=broken):
            r = await self.c.post("/app/api/folder", json={}, headers=H)
        self.assertEqual((r.status, (await r.json())["error"]), (500, "cant_open"))

    async def test_health(self):
        h = await (await self.c.get("/app/api/health")).json()
        self.assertIn(h["status"], ("ok", "warn", "fail"))
        ids = [c["id"] for c in h["checks"]]
        self.assertEqual(ids, ["server", "discovery", "firewall"] + modules.IDS)   # the PC, then every module
        for c in h["checks"]:
            self.assertIn(c["status"], ("ok", "warn", "fail"))
            self.assertTrue(c["detail"] and c["name"])
            if c["status"] == "fail":
                self.assertTrue(c["fix"], c)
        rows = {c["id"]: c for c in h["checks"]}
        self.assertTrue(rows["uptime"]["off"])                      # off by default: an "Off" row, nothing to fix
        self.assertEqual(rows["uptime"]["name"], "Uptime")
        # the CLI's way: the admin key, this PC only
        self.assertEqual((await self.c.get("/pc/api/health")).status, 403)
        r = await self.c.get("/pc/api/health", headers={"X-Statspad-Admin": self.app["admin_key"]})
        self.assertEqual([c["id"] for c in (await r.json())["checks"]], ids)


def fake_app(**rt):
    return {"rt": dict(rt), "cfg": {}, "state": {"msg": {}}}


class HealthChecks(unittest.IsolatedAsyncioTestCase):
    async def test_a_slow_check_is_a_warn_not_a_hang(self):
        def slow(app):
            time.sleep(0.5)
            return health.row("ok", "late")
        t0 = time.monotonic()
        out = await health.run({}, timeout=0.1, checks=[("slow", "Slow", slow),
                                                        ("fine", "Fine", lambda app: health.row("ok", "yes"))])
        self.assertLess(time.monotonic() - t0, 0.45)
        self.assertEqual(out["status"], "warn")
        self.assertEqual([c["status"] for c in out["checks"]], ["warn", "ok"])
        self.assertIn("Couldn't check", out["checks"][0]["detail"])
        self.assertTrue(out["checks"][0]["unchecked"])
        self.assertNotIn("unchecked", out["checks"][1])
        await asyncio.sleep(0.5)                                     # let the worker thread finish

    async def test_a_broken_check_is_a_warn_with_its_reason(self):
        def broken(app):
            raise KeyError("rt")
        out = await health.run({}, checks=[("b", "B", broken), ("f", "F", lambda app: health.row("fail", "no", "x"))])
        self.assertEqual(out["status"], "fail")
        self.assertEqual(out["checks"][0]["status"], "warn")
        self.assertIn("rt", out["checks"][0]["detail"])

    def test_server_row(self):
        self.assertEqual(health.server(fake_app())["status"], "warn")
        self.assertEqual(health.server(fake_app(port=8790))["status"], "ok")
        r = health.server(fake_app(port=9000))
        self.assertEqual(r["status"], "warn")
        self.assertIn("Reset", r["fix"])
        self.assertEqual(health.server(fake_app(port=9000, port_forced=True))["status"], "ok")

    def test_discovery_row(self):
        self.assertEqual(health.discovery(fake_app())["status"], "warn")
        self.assertEqual(health.discovery(fake_app(mdns={"ok": True, "host": "pc.local"}))["status"], "ok")
        r = health.discovery(fake_app(mdns={"ok": False, "error": "no network"}))
        self.assertEqual(r["status"], "fail")
        self.assertTrue(r["fix"])
        a = fake_app()
        a["cfg"]["mdns"] = False
        self.assertEqual(health.discovery(a)["status"], "warn")

    def test_firewall_row(self):
        for op, want in ((platform.ok("Statspad"), "ok"), (platform.absent(), "warn"),
                         (platform.failed("netsh didn't answer"), "warn")):
            with mock.patch.object(platform, "features", return_value=mock.Mock(firewall_rule=lambda: op)):
                r = health.firewall({})
            self.assertEqual(r["status"], want, op)
            if want == "warn":
                self.assertIn("docs/install.md", r["fix"])
        with mock.patch.object(platform, "features", return_value=mock.Mock(spec=[])):
            self.assertEqual(health.firewall({})["status"], "ok")      # macOS / Linux: not checked

    def test_windows_firewall_reads_netsh_exit_codes_only(self):
        seen = []

        def run(codes):
            def fake(cmd, **kw):
                seen.append(cmd)
                self.assertEqual(kw["timeout"], windows.FIREWALL_TIMEOUT)
                return subprocess.CompletedProcess(cmd, codes.pop(0), "", "")
            return fake
        with mock.patch.object(windows, "RUN", run([1, 0])):
            r = windows.firewall_rule()
        self.assertTrue(r.is_ok)
        self.assertEqual(r.detail, "statspad.exe")
        self.assertEqual(seen[0][:5], ["netsh", "advfirewall", "firewall", "show", "rule"])
        self.assertIn("dir=in", seen[0])
        with mock.patch.object(windows, "RUN", run([1, 1])):
            self.assertTrue(windows.firewall_rule().is_absent)
        with mock.patch.object(windows, "RUN", side_effect=subprocess.TimeoutExpired("netsh", 2)):
            self.assertTrue(windows.firewall_rule().is_failed)
        with mock.patch.object(windows, "RUN", side_effect=OSError("no netsh")):
            self.assertTrue(windows.firewall_rule().is_failed)

    @unittest.skipUnless(os.name == "nt", "Windows adapter")
    def test_open_folder_refuses_anything_but_a_folder(self):
        with mock.patch.object(os, "startfile", create=True) as sf:
            with self.assertRaises(OSError):
                windows.open_folder(__file__)
            sf.assert_not_called()

    def test_feed_rows(self):
        a = fake_app()
        a["settings"] = {"location": {"name": "Berlin"}}
        with mock.patch("statspad.modules.is_on", return_value=True):
            self.assertEqual(health.markets(a)["status"], "warn")              # nothing yet
            a["rt"]["feeds"] = {"markets": {"at": time.time()}}
            self.assertEqual(health.markets(a)["status"], "ok")
            a["rt"]["feeds"] = {"markets": {"at": time.time(), "error": "HTTP 500"}}
            r = health.markets(a)
            self.assertEqual(r["status"], "fail")
            self.assertIn("HTTP 500", r["detail"])
            a["settings"] = {}
            self.assertEqual(health.weather(a)["status"], "warn")
        with mock.patch("statspad.modules.is_on", return_value=False), \
                mock.patch("statspad.modules.support", return_value=None):
            r = health.markets(a)
            self.assertEqual((r["status"], r["detail"], r["off"]), ("ok", "Off", True))   # an "Off" row
            self.assertIn("Settings", r["fix"])

    async def test_module_rows(self):
        """A module with no check of its own: working, stopped with an error (fail, with a fix), Off, or can't run."""
        async def crash():
            raise RuntimeError("hid device gone")

        async def forever():
            await asyncio.sleep(60)
        a = fake_app()
        a["jobs"] = {"battery": asyncio.ensure_future(forever())}
        check = health.module("battery")
        with mock.patch("statspad.modules.is_on", return_value=True):
            self.assertEqual(health.module("macros")(a), {"status": "ok", "detail": "On", "fix": ""})
            self.assertEqual(check(a)["detail"], "On")
            a["state"]["msg"]["battery"] = "{}"
            self.assertEqual(check(a), {"status": "ok", "detail": "Working", "fix": ""})
            a["jobs"]["battery"].cancel()                               # cancelled (turned off): not an error
            await asyncio.sleep(0)
            self.assertEqual(check(a)["status"], "ok")
            a["jobs"]["battery"] = asyncio.ensure_future(crash())
            await asyncio.sleep(0)
            r = check(a)
            self.assertEqual(r["status"], "fail")
            self.assertIn("hid device gone", r["detail"])
            self.assertIn("Restart Statspad", r["fix"])
        with mock.patch("statspad.modules.is_on", return_value=False):
            with mock.patch("statspad.modules.support", return_value=None):
                r = check(a)
                self.assertEqual((r["status"], r["detail"], r["off"]), ("ok", "Off", True))
                self.assertIn("Battery", r["fix"])
            with mock.patch("statspad.modules.support", return_value="Needs the hidapi package"):
                r = check(a)
                self.assertEqual((r["detail"], r["fix"], r["off"]), ("Off (Needs the hidapi package)", "", True))

    def test_calendar_row(self):
        a = fake_app()
        a["onboard"] = mock.Mock(calendar_url=mock.Mock(return_value=""))
        with mock.patch("statspad.modules.is_on", return_value=True):
            r = health.calendar(a)
            self.assertEqual(r["status"], "warn")
            self.assertIn("calendar link", r["fix"])
            a["onboard"].calendar_url.return_value = "https://example.invalid/cal.ics"
            self.assertEqual(health.calendar(a)["status"], "warn")       # nothing yet
            a["rt"]["feeds"] = {"calendar": {"at": time.time(), "error": "HTTP 404"}}
            r = health.calendar(a)
            self.assertEqual(r["status"], "fail")
            self.assertIn("HTTP 404", r["detail"])
            a["rt"]["feeds"] = {"calendar": {"at": time.time()}}
            self.assertEqual(health.calendar(a)["status"], "ok")

    def test_every_module_has_a_row(self):
        ids = [c for c, _n, _f in health.CHECKS]
        self.assertEqual(ids[:3], ["server", "discovery", "firewall"])
        self.assertEqual(ids[3:], modules.IDS)
        self.assertEqual(len(set(ids)), len(ids))


if __name__ == "__main__":
    unittest.main()
