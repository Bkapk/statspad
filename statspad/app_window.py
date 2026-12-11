# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC's own app page: /app (web/app.html), in the tray app's window or in this PC's browser.

The PC is the owner of its Statspad, never a screen: this page needs no pairing code and no screen key. It shows
Overview, Devices, Pair a new device, Health, Settings and About, through /app/api/* and the setup API.

Who gets in (the same local session setup uses, onboard.Onboard.who; never loopback alone, since several Windows
accounts can share this PC and each can reach 127.0.0.1):
- the tray app's window: at each start the server makes a random owner token (64 hex, in memory only) and hands it to
  the tray app in its authenticated hello over the loopback link (statspad/shell.py). The tray opens
  /app#owner=<token>; the page takes the token out of the address, keeps it in memory, and trades it at
  POST /app/api/session (header X-Statspad-Owner) for a local session token. Loopback client and Host only.
- this PC's browser: a one-time link, /app/open?t=..., which setup's Finish gives this PC's browser, and which
  `statspad open` / `statspad page app` get with the admin key (as `statspad setup` does for /setup/open). It
  redirects to /app#s=<session token>.
A local session is in memory, bound to the address it was given to, counts only from loopback, and is never a cookie
(browsers send cookies to every port on 127.0.0.1, where another Windows account may listen). The page
keeps the token in sessionStorage (per origin, port included) and sends it in X-Statspad-Session. Screens on the
network keep exactly the access they had: /app and its API refuse anything not on this PC.
The page is served with a strict Content-Security-Policy: its inline scripts and style by hash, nothing else. The
Home grid packer (web/grid.js, a file the dashboard loads) is put inline as the page is served, so the policy names
no host: CSP has no IPv6 host sources, and a page on [::1] would lose the file.
"""
import asyncio
import base64
import hashlib
import hmac
import re
import secrets
import webbrowser

from aiohttp import web

from . import __version__, access, health, layout, onboard, pairing, paths, platform, ports, shell
from .onboard import Fail

OWNER_HEADER = "X-Statspad-Owner"
PAGE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff"}


_PAGE = {}                        # (app.html, grid.js stats) -> (the page as served, its policy)
GRID_TAG = b'<script src="/grid.js"></script>'


def _stat(f):
    try:
        st = f.stat()
        return (str(f), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(f), None, None)


def _lf(b):
    """Line ends as LF: CRLF and a lone CR alike (the HTML parser turns both into LF before the hash is taken)."""
    return b.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def page_built(f):
    """app.html as served and its policy. Served with LF line ends (browsers hash inline blocks as LF: a CRLF checkout
    too), and web/grid.js put inline in place of its <script src>. The policy: the inline <script> and
    <style> blocks by SHA-256, the API on this origin, images from it or data: (the CSS icons; the pairing QR is
    inline SVG), no frames, forms, plugins or script hosts."""
    g = f.parent / "grid.js"
    key = (_stat(f), _stat(g))
    if key not in _PAGE:
        html = _lf(f.read_bytes())
        if GRID_TAG in html and g.is_file():
            code = _lf(g.read_bytes())
            for bad in (b"</script", b"<!--"):      # either would end or change the inline block early
                if bad in code.lower():
                    raise ValueError("web/grid.js can't be put inline: it contains %s" % bad.decode())
            html = html.replace(GRID_TAG, b"<script>\n" + code + b"</script>")

        def hashes(tag):
            return " ".join("'sha256-%s'" % base64.b64encode(hashlib.sha256(m).digest()).decode()
                            for m in re.findall(rb"<%s>(.*?)</%s>" % (tag, tag), html, re.S))
        _PAGE.clear()
        _PAGE[key] = (html, "default-src 'none'; script-src %s; style-src %s; connect-src 'self'; img-src 'self' "
                      "data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" % (
                          hashes(b"script") or "'none'", hashes(b"style") or "'none'"))
    return _PAGE[key]


def page_csp(f):
    """The policy app.html is served with (page_built)."""
    return page_built(f)[1]


def this_pc(req):
    """A loopback client that asked for a loopback host (127.0.0.1, localhost, [::1])."""
    return access.is_loopback(req.remote) and access.is_loopback_host(req.host)


def owner_url(app, port):
    """The address the tray app's window opens: the token rides in the fragment, which no request carries."""
    return "http://127.0.0.1:%d/app#owner=%s" % (port, app["owner_token"])


def local_api(fn):
    """The setup API's checks (onboard.api: the CSRF header on POST, JSON, errors), and only a local session on this
    PC: a screen's admin session (a tablet) gets 403 here."""
    async def only_local(req, b, who):
        if who[0] != "local" or not this_pc(req):
            raise Fail(403, "pc_only", "This is only for the PC itself.")
        return await fn(req, b, who)
    return onboard.api()(only_local)


async def page(req):
    if not this_pc(req):
        return web.Response(status=403, text="Statspad's app page opens only on the PC itself. Screens use the "
                            "dashboard: http://<this PC>:<port>/", headers=access.NO_STORE)
    f = paths.web_dir() / "app.html"
    if not f.is_file():
        return web.Response(status=503, text="The app page isn't installed.", headers=access.NO_STORE)
    body, csp = page_built(f)
    return web.Response(body=body, content_type="text/html", charset="utf-8",
                        headers=dict(PAGE_HEADERS, **{"Content-Security-Policy": csp}))


async def session(req):
    """POST /app/api/session with X-Statspad-Owner: the tray window's token for a local session token
    ({"session": ...}), which the page sends in X-Statspad-Session from then on."""
    if not this_pc(req):
        return web.json_response({"error": "pc_only", "message": "Only on the PC itself."}, status=403,
                                 headers=access.NO_STORE)
    given = req.headers.get(OWNER_HEADER, "")
    want = req.app["owner_token"]
    if not given or not hmac.compare_digest(given.encode("utf-8", "replace"), want.encode()):
        return web.json_response({"error": "bad_token", "message": "Open Statspad from its tray icon again."},
                                 status=401, headers=access.NO_STORE)
    tok = req.app["onboard"].open_session(None, "local", None, req.remote, app_page=True)
    return web.json_response({"ok": True, "session": tok}, headers=access.NO_STORE)


async def app_open(req):
    """GET /app/open?t=<one-time link>: this PC's browser trades the link for a local session, then lands on /app."""
    ob = req.app["onboard"]
    good = ob.use_link(req.query.get("t"), "app")         # spent by any try, even a refused one from the network
    if not this_pc(req) or not good:
        return web.Response(status=403, text="This link has expired or was already used. Run `statspad open` on this "
                            "PC, or open Statspad from its tray icon.", headers=access.NO_STORE)
    # the session token rides in the fragment (no request or log carries it); the page moves it to sessionStorage
    tok = ob.open_session(None, "local", None, req.remote, app_page=True)
    to = "/app#s=%s%s" % (tok, "&go=pair" if req.query.get("n") == "pair" else "")
    return web.HTTPFound(to, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


# ---------- the app page's API ----------
def online_ids(app):
    return {s["screen"] for s in app["sessions"].values()} | set(app.get("demo_online", ()))


def devices_body(app):
    p, owner = app["pairing"], app["onboard"].state.owner
    on = online_ids(app)
    items = [dict(s, owner=s["id"] == owner, online=s["id"] in on) for s in p.list()]
    return {"devices": items, "online": sum(1 for s in items if s["online"]), "owner": owner,
            "perms": list(pairing.PERMS)}


@local_api
async def api_overview(req, b, who):
    app, ob = req.app, req.app["onboard"]
    port = access.port_of(req)
    devs = devices_body(app)
    return {"name": app["pairing"].device["name"], "version": __version__, "running": True, "port": port,
            "port_outside": not ports.FIRST <= port <= ports.LAST, "port_forced": bool(app["rt"].get("port_forced")),
            "range": [ports.FIRST, ports.LAST], "lan_url": onboard.lan_url(app, req), "hostname": app["mdns_host"],
            "setup_done": ob.state.done, "tray": shell.active(), "demo": bool(app.get("demo")),
            "started": app["rt"].get("started"), "paired": len(devs["devices"]), "online": devs["online"],
            "updates": dict(app["updates"].view(), on=ob.module_on("updates")),
            "data_dir": str(ob.state.file.parent)}


@local_api
async def api_devices(req, b, who):
    return devices_body(req.app)


@local_api
async def api_layout(req, b, who):
    """Every screen's Home layout, the default and the sizes each tile allows (layout.body)."""
    return layout.body(req.app, online_ids(req.app))


@local_api
async def api_layout_save(req, b, who):
    """{screen, land, port, rev}, or {screen, reset: true}: one screen's Home ("default": the shared one). A stale
    rev is a 409 with the newest layout in "current"; only that screen gets the push."""
    try:
        return await layout.save(req.app, b, online_ids(req.app))
    except layout.Stale as e:
        raise Fail(409, "stale", "Someone else changed this Home while you were editing.", current=e.current)


@local_api
async def api_rename(req, b, who):
    req.app["pairing"].rename(str(b.get("id", "")), b.get("name"))
    return devices_body(req.app)


@local_api
async def api_perms(req, b, who):
    req.app["pairing"].set_perms(str(b.get("id", "")), b.get("perms"))
    return devices_body(req.app)


@local_api
async def api_unpair(req, b, who):
    """Unpair: the device's key stops working and its open connections close now (pairing.revoke -> access.kick)."""
    app, ob, sid = req.app, req.app["onboard"], str(b.get("id", ""))
    app["pairing"].revoke(sid)
    if ob.state.owner == sid:
        ob.state.owner = None
        ob.state.save()
    print("pairing: unpaired %s (app page)" % sid)
    await asyncio.sleep(0)                               # let kick() close its connections before the answer
    return devices_body(app)


@local_api
async def api_health(req, b, who):
    return await health.run(req.app)


@local_api
async def api_modules(req, b, who):
    """Modules after setup: the same list as setup's step 2 (onboard.modules: id, name, desc, on, supported, reason)."""
    return {"modules": req.app["onboard"].modules()}


@local_api
async def api_modules_save(req, b, who):
    """{"modules": {"<id>": true | false, ...}}: turn modules on or off, through setup's own save (onboard.save_one):
    the same checks (known ids, can run here), setup.json, pages and Home re-laid out, background work of a module
    turned off stopped, and every connected screen sent its new pages and tiles at once (no re-pairing)."""
    if set(b) != {"modules"}:
        raise Fail(400, "bad_modules", "Send {\"modules\": {\"<module id>\": true or false}}")
    await onboard.save_one(req.app, req, "modules", b["modules"])
    return {"ok": True, "modules": req.app["onboard"].modules()}


@access.admin
async def pc_health(req, b):
    """For `statspad status` (loopback + the admin key): the same rows as the app page's Health."""
    return await health.run(req.app)


@local_api
async def api_port_reset(req, b, who):
    """Settings, Port, Reset: forget the saved port (as `statspad port reset`); it takes effect at the next start."""
    app, ob = req.app, req.app["onboard"]
    was = ports.forget(ob.cfg_path)
    if was is False:
        raise Fail(500, "cant_write", "Couldn't change %s. Remove its \"port\" line by hand." % ob.cfg_path)
    return {"ok": True, "forgot": was, "first": ports.FIRST, "last": ports.LAST, "port": access.port_of(req),
            "forced": bool(app["rt"].get("port_forced")), "restart": True}


@local_api
async def api_folder(req, b, who):
    """Settings, Data folder, Open: shows it in Explorer / Finder (the platform adapter; nothing else runs)."""
    d = req.app["onboard"].state.file.parent
    try:
        await asyncio.get_running_loop().run_in_executor(None, platform.features().open_folder, str(d))
    except (OSError, AttributeError) as e:
        raise Fail(500, "cant_open", "Couldn't open %s: %s" % (d, e), path=str(d))
    return {"ok": True, "path": str(d)}


async def open_in_browser(req):
    """"Open in browser instead" (the app page's About and setup's last step): a fresh one-time /app/open link, which
    the server opens in this PC's default browser (the tray window can't hand a link to the browser). With
    STATSPAD_NO_BROWSER, in CI or in the demo it only answers with the link, for the page to follow itself."""
    url = "http://127.0.0.1:%d/app/open?t=%s" % (access.port_of(req), req.app["onboard"].new_link("app"))
    opened = False
    if onboard.may_open_browser(clicked=True) and not req.app.get("demo"):
        opened = await asyncio.get_running_loop().run_in_executor(None, webbrowser.open, url)
    return {"opened": bool(opened), "url": url, "expires_in": onboard.LINK_TTL}


@local_api
async def api_browser(req, b, who):
    return dict(await open_in_browser(req), ok=True)


def setup(app):
    app["owner_token"] = secrets.token_hex(32)           # this run only; only the tray app's hello carries it
    r = app.router
    r.add_get("/app", page)
    r.add_get("/app/open", app_open)
    r.add_post("/app/api/session", session)
    r.add_get("/app/api/overview", api_overview)
    r.add_get("/app/api/devices", api_devices)
    r.add_post("/app/api/devices/rename", api_rename)
    r.add_post("/app/api/devices/perms", api_perms)
    r.add_post("/app/api/devices/unpair", api_unpair)
    r.add_get("/app/api/layout", api_layout)
    r.add_post("/app/api/layout", api_layout_save)
    r.add_get("/app/api/health", api_health)
    r.add_get("/app/api/modules", api_modules)
    r.add_post("/app/api/modules", api_modules_save)
    r.add_post("/app/api/port/reset", api_port_reset)
    r.add_post("/app/api/folder", api_folder)
    r.add_post("/app/api/browser", api_browser)
    r.add_get("/pc/api/health", pc_health)
