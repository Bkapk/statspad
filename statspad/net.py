# SPDX-License-Identifier: AGPL-3.0-or-later
"""One TLS context for every outbound HTTPS request (weather, markets, calendar feeds, AI providers).

The packaged macOS app carries its own Python, which has no system CA list, so a plain urlopen fails with
CERTIFICATE_VERIFY_FAILED there. certifi's CA bundle is shipped with the app (packaging/statspad.spec); when certifi
isn't importable (a source run without it) the platform default is used. Loopback calls (http://127.0.0.1) never
need this and don't use it."""
import ssl

_ctx = None


def ssl_context():
    """The shared verifying context: the platform's trust (system store, SSL_CERT_FILE, a company or local CA) plus
    certifi's CA bundle on top when it's available. Built once. Never turns verification off."""
    global _ctx
    if _ctx is None:
        ctx = ssl.create_default_context()
        try:
            import certifi
            ctx.load_verify_locations(cafile=certifi.where())
        except Exception:                                # no certifi, or a missing or unreadable bundle: platform only
            pass
        _ctx = ctx
    return _ctx


def urlopen(req, timeout):
    """urllib.request.urlopen with the shared context (the context only matters for https URLs)."""
    import urllib.request
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())


def urlopen_local(url, timeout):
    """A loopback request that never goes through an HTTP(S)_PROXY or the system proxy."""
    import urllib.request
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=timeout)


def urlopen_https(req, timeout):
    """urlopen for a user-supplied link (the calendar): follows redirects only to https, so a link can't bounce the
    PC to a plain-http address on this network."""
    import urllib.error
    import urllib.request

    class HttpsOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not newurl.lower().startswith("https://"):
                raise urllib.error.URLError("redirect to a non-https address refused")
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl_context()), HttpsOnly()).open(req, timeout)


def connector():
    """An aiohttp connector that verifies with the shared context. Call inside the running loop."""
    import aiohttp
    return aiohttp.TCPConnector(ssl=ssl_context())
