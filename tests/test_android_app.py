# SPDX-License-Identifier: AGPL-3.0-or-later
"""The installable Android app: its one origin (access.APP_ORIGIN) may pair, sign in and load pictures, and nothing else."""
import base64
import hashlib
import re
import sys
import tempfile
import unittest
from pathlib import Path

from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

from statspad import access, server
from tests.helpers import answer, pair
from tests.test_pairing import CFG

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_app  # noqa: E402

APP = {"Origin": access.APP_ORIGIN}
CORS = "Access-Control-Allow-Origin"


class AppOrigin(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = server.make_app(dict(CFG), tempfile.mkdtemp())
        self.c = TestClient(TestServer(self.app))
        await self.c.start_server()
        self.addAsyncCleanup(self.c.close)

    async def test_it_can_pair_and_sign_in(self):
        r = await self.c.options("/pair", headers=APP)
        self.assertEqual((r.status, r.headers[CORS], r.headers["Access-Control-Allow-Headers"]),
                         (204, access.APP_ORIGIN, "Content-Type"))
        code = self.app["pairing"].new_code()["code"]
        r = await self.c.post("/pair", json={"code": code, "name": "Phone"}, headers=APP)
        self.assertEqual((r.status, r.headers[CORS]), (200, access.APP_ORIGIN))
        key, sid = pair(self.app)
        ws = await self.c.ws_connect("/ws", headers=APP)
        self.assertTrue((await answer(ws, key, sid))["ok"])

    async def test_hello_and_refusals_are_readable(self):
        r = await self.c.get("/hello", headers=APP)
        self.assertEqual((r.headers[CORS], (await r.json())["id"]), (access.APP_ORIGIN, self.app["pairing"].device["id"]))
        r = await self.c.get("/art", headers=APP)                      # still needs a ticket
        self.assertEqual((r.status, r.headers[CORS]), (401, access.APP_ORIGIN))

    async def test_nothing_else_is_open_to_it(self):
        for path in ("/setup/api/session", "/pc/api/screens", "/app/api/session", "/pair/resume"):
            for method in ("POST", "OPTIONS"):
                r = await self.c.request(method, path, headers=APP)
                self.assertEqual((r.status, r.headers.get(CORS)), (403, None), (method, path))
        self.assertNotIn(CORS, (await self.c.get("/", headers=APP)).headers)

    async def test_lookalike_origins_are_refused(self):
        for o in ("http://go.statspad.app", "https://statspad.app", "https://go.statspad.app:8443",
                  "https://go.statspad.app.evil.example", "https://evil.example", "null"):
            r = await self.c.post("/pair", json={}, headers={"Origin": o})
            self.assertEqual((r.status, r.headers.get(CORS)), (403, None), o)
            self.assertNotIn(CORS, (await self.c.get("/hello", headers={"Origin": o})).headers, o)
            with self.assertRaises(WSServerHandshakeError):
                await self.c.ws_connect("/ws", headers={"Origin": o})


class Site(unittest.TestCase):
    def test_the_built_page_runs_only_its_own_script(self):
        out = Path(tempfile.mkdtemp())
        build_app.build(out)
        html = (out / "index.html").read_bytes().decode()
        js = re.search(r"<script>(.*?)</script>", html, re.S).group(1)
        csp = re.search(r'Content-Security-Policy" content="([^"]+)"', html).group(1)
        self.assertIn("'sha256-%s'" % base64.b64encode(hashlib.sha256(js.encode()).digest()).decode(), csp)
        self.assertNotIn("unsafe-inline", csp.split("style-src")[0])
        self.assertEqual((out / "CNAME").read_text().strip(), "go.statspad.app")
        self.assertIn("APP_AT = '%s'" % access.APP_ORIGIN, js)          # the page and the server agree
        for name in ("grid.js", "sw.js", "manifest.webmanifest", "icons/icon-512.png"):
            self.assertTrue((out / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
