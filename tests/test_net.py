# SPDX-License-Identifier: AGPL-3.0-or-later
"""Outbound HTTPS uses one verifying context (statspad/net.py): the packaged Mac app has no CA list of its own."""
import re
import ssl
import sys
import unittest
from pathlib import Path
from unittest import mock

from statspad import feeds, net

PACKAGE = Path(__file__).resolve().parent.parent / "statspad"

# Loopback-only callers, which never speak TLS: the CLI and the tray link (the server's own address), the shell's
# /hello check and Ollama on localhost.
LOOPBACK = {"cli.py", "shell.py", "onboard.py", "net.py"}


class SslContext(unittest.TestCase):
    def setUp(self):
        net._ctx = None
        self.addCleanup(setattr, net, "_ctx", None)

    def test_verifies_and_is_shared(self):
        a = net.ssl_context()
        self.assertIsInstance(a, ssl.SSLContext)
        self.assertEqual(a.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(a.check_hostname)
        self.assertIs(net.ssl_context(), a)

    def test_adds_certifi_on_top_of_the_platform_trust(self):
        fake = mock.Mock(where=mock.Mock(return_value="/x/cacert.pem"))
        with mock.patch.dict(sys.modules, {"certifi": fake}), \
                mock.patch.object(net.ssl, "create_default_context") as cdc:
            net.ssl_context()
        cdc.assert_called_once_with()                    # system store and SSL_CERT_FILE stay trusted
        cdc.return_value.load_verify_locations.assert_called_once_with(cafile="/x/cacert.pem")

    def test_falls_back_to_the_default_without_certifi(self):
        with mock.patch.dict(sys.modules, {"certifi": None}), \
                mock.patch.object(net.ssl, "create_default_context") as cdc:
            net.ssl_context()
        cdc.assert_called_once_with()

    def test_falls_back_when_the_bundle_is_unreadable(self):
        fake = mock.Mock(where=mock.Mock(return_value="/missing/cacert.pem"))
        with mock.patch.dict(sys.modules, {"certifi": fake}):
            ctx = net.ssl_context()                      # create_default_context raises OSError, then the default
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)

    def test_certifi_bundle_exists_when_installed(self):
        try:
            import certifi
        except ImportError:
            self.skipTest("certifi isn't installed here")
        self.assertTrue(Path(certifi.where()).is_file())


class CallSites(unittest.TestCase):
    def test_no_outbound_call_skips_the_shared_context(self):
        """Every urlopen and aiohttp session in the package goes through net, except the loopback-only callers."""
        bad = []
        for p in sorted(PACKAGE.glob("*.py")):
            if p.name in LOOPBACK:
                continue
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#", 1)[0]
                if re.search(r"urllib\.request\.(urlopen|build_opener)\(", code) or \
                        re.search(r"\bhttp\.client\.HTTPSConnection\(", code):
                    bad.append("%s:%d %s" % (p.name, n, line.strip()))
                if re.search(r"aiohttp\.ClientSession\(", code) and "connector=net.connector()" not in code:
                    bad.append("%s:%d %s" % (p.name, n, line.strip()))
        self.assertEqual(bad, [])

    def test_the_known_https_callers_use_net(self):
        for name, needle in (("feeds.py", "net.urlopen("), ("server.py", "net.urlopen("), ("voice.py", "net.urlopen("),
                             ("assistant.py", "connector=net.connector()"), ("mcp.py", "connector=net.connector()")):
            self.assertIn(needle, (PACKAGE / name).read_text(encoding="utf-8"), name)

    def test_feeds_pass_the_shared_context(self):
        sentinel = object()
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = b"{}"
        with mock.patch.object(net, "ssl_context", return_value=sentinel), \
                mock.patch("urllib.request.urlopen", return_value=resp) as uo:
            feeds.get_json("https://api.open-meteo.com/v1/forecast")
        self.assertIs(uo.call_args.kwargs["context"], sentinel)

    def test_calendar_passes_the_shared_context(self):
        sentinel = object()
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = b""
        with mock.patch.object(net, "ssl_context", return_value=sentinel), \
                mock.patch("urllib.request.HTTPSHandler.__init__", return_value=None) as hh, \
                mock.patch("urllib.request.OpenerDirector.open", return_value=resp) as uo, \
                mock.patch.object(feeds, "calendar_view", return_value={}):
            feeds.fetch_calendar("webcal://example.com/a.ics")
        self.assertIs(hh.call_args.kwargs["context"], sentinel)
        self.assertTrue(uo.call_args.args[0].full_url.startswith("https://"))

    def test_calendar_refuses_a_redirect_to_http_and_a_huge_file(self):
        import urllib.error
        import urllib.request
        with mock.patch("urllib.request.OpenerDirector.open") as op:
            for url in ("http://example.com/a.ics", "file:///etc/passwd"):
                self.assertRaises(ValueError, feeds.fetch_calendar, url)
            op.assert_not_called()
            resp = mock.MagicMock()
            resp.__enter__.return_value.read.return_value = b"x" * (feeds.CAL_MAX_BYTES + 1)
            op.return_value = resp
            with self.assertRaises(ValueError):
                feeds.fetch_calendar("https://example.com/a.ics")
            resp.__enter__.return_value.read.assert_called_with(feeds.CAL_MAX_BYTES + 1)
        # the redirect handler the opener carries: https yes, http no
        captured = {}
        with mock.patch("urllib.request.build_opener", side_effect=lambda *h: captured.setdefault("h", h) and mock.Mock()):
            net.urlopen_https(urllib.request.Request("https://example.com/a.ics"), 5)
        redirect = captured["h"][1]
        req = urllib.request.Request("https://example.com/a.ics")
        self.assertIsNotNone(redirect.redirect_request(req, None, 302, "Found", {}, "https://other.example/b.ics"))
        for bad in ("http://127.0.0.1:8790/hello", "ftp://x/y"):
            with self.assertRaises(urllib.error.URLError):
                redirect.redirect_request(req, None, 302, "Found", {}, bad)


class Connector(unittest.TestCase):
    def test_aiohttp_connector_uses_the_context(self):
        import asyncio

        async def make():
            c = net.connector()
            try:
                return c._ssl
            finally:
                await c.close()
        self.assertIs(asyncio.run(make()), net.ssl_context())


if __name__ == "__main__":
    unittest.main()
