# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who may talk to the server, and what each paired screen may do.

- Network guard (every request): only addresses that aren't on the public internet (your LAN, loopback, link-local,
  Tailscale's 100.64/10) unless "allow_public": true in config.json; the Host header must be an IP address,
  localhost or one of this PC's own names (stops DNS rebinding); WebSocket, POST and PC-admin requests that carry
  an Origin must come from the same host they were sent to, or from the installable Android app's page (APP_ORIGIN),
  which may use only the routes in APP_PATHS.
- /hello: public facts the screen uses to find this PC again (device ID, name, version, addresses, capabilities).
  No secrets. Readable cross-origin only by a Statspad page (IP or .local origin, same port), so a page loaded from
  an old address can probe new ones; with a screen id and a nonce it also proves it is the paired PC.
- /pair, /pair/wait: a screen trades a pairing code for a request, and collects its key once the PC approved it.
- /pc/api/*: pairing and screen management for `statspad pair|screens|revoke|...`. Loopback only, plus the admin
  key that only this user can read (keychain or data folder).
- WebSocket sign-in: challenge-response (the server's nonce, signed with the screen's key). The key never travels
  in a URL or a sign-in. Broadcasts reach only screens allowed to see them (clipboard: remote; chat, voice and
  conversation: assistant).
  Each session gets a ticket for <img>/<audio> URLs (/art, /winicon, /tts), valid only while that session lives.
"""
import asyncio
import hmac
import ipaddress
import json
import re
import secrets
import socket
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

from . import __version__, modules, pairing, ports

NO_STORE = {"Cache-Control": "no-store"}
# The installable Android app: web/index.html, served over HTTPS from here (tools/build_app.py). Chrome installs only
# HTTPS pages, and lets this one reach the PC's plain http address once the user allows "local network". Its page may
# use exactly the routes a screen needs; pairing and sign-in are the same as for any other screen.
APP_ORIGIN = "https://go.statspad.app"
APP_PATHS = frozenset({"/hello", "/ws", "/pair", "/pair/link", "/pair/wait", "/art", "/winicon", "/tts"})
AUTH_WAIT = 5                    # s a new WebSocket has to sign in

# What each WebSocket message needs once signed in. Default deny: a type that isn't listed (including "auth",
# which only counts during sign-in) is refused. A message with no type at all is a button press (an action id).
# tests/test_pairing.py checks this table against every type server.handle() dispatches.
MSG_PERM = {
    None: "macros",
    "ping": None, "screen_info": None,         # a screen reports its own form and Home size
    "handoff": None,                           # a paired Safari tab asks for the iOS Home Screen handoff (pairing.py, 6)
    "todo": "view", "chart": "view", "audio": "view", "windows": "view",
    "settings": "admin", "geocode": "admin", "update": "admin",
    "layout": "admin",                         # this screen's own Home (layout.from_screen)
    "ask": "assistant", "chat_clear": "assistant", "voice": "assistant", "conv": "assistant", "mics": "assistant",
    "usage_refresh": "assistant",              # forces a Claude probe, which spends the subscription
    "media": "media", "volume": "media", "mute": "media", "audio_out": "media",
    "remote": "remote", "focus": "remote", "clipboard": "remote",
}
# What each pushed message (publish/broadcast, and the replay to a new screen) needs. Default deny: a type that
# isn't listed reaches no one. tests/test_pairing.py checks it against every type server.py pushes.
OUT_PERM = {
    "stats": "view", "usage": "view", "weather": "view", "markets": "view", "calendar": "view",
    "battery": "view", "media": "view", "audio": "view", "windows": "view", "remote": "view", "todo": "view",
    "settings": "view", "tts": "view", "uptime": "view", "update": "view",
    "layout": "view",                          # only to the one screen it is for (layout.push)
    "clipboard": "remote",
    "chat_user": "assistant", "chat_partial": "assistant", "chat_done": "assistant", "chat_history": "assistant",
    "conv": "assistant", "voice_state": "assistant", "voice_text": "assistant", "voice_level": "assistant",
    "say": "assistant", "mics": "assistant",
}
_TYPE = re.compile(r'\{\s*"type"\s*:\s*"([a-z_]+)"')


def known(msg_type):
    """A type MSG_PERM lists (None, a button press, included). Anything else is refused before dispatch."""
    return (msg_type is None or isinstance(msg_type, str)) and msg_type in MSG_PERM


def may_receive(app, ws, text):
    """The one gate for everything the PC pushes (broadcasts and the replay to a screen that just connected), for a
    JSON message whose "type" comes first, as publish() writes it. Unlisted: no one. The screen needs the type's
    permission, and the module that pushes it must be on."""
    m = _TYPE.match(text)
    if not m or m.group(1) not in OUT_PERM:
        return False
    return allows(app, ws, OUT_PERM[m.group(1)]) and modules.push_on(app, m.group(1))


# ---------- addresses and names ----------
def ip_of(addr):
    try:
        ip = ipaddress.ip_address((addr or "").split("%")[0])
    except ValueError:
        return None
    return ip.ipv4_mapped if getattr(ip, "ipv4_mapped", None) else ip


def is_lan(addr):
    """Private, link-local, loopback or Tailscale (100.64/10, kept on purpose). 198.18/15 (benchmarking, used by some
    VPN/proxy tools for local addresses) also counts as private here. 6to4 and Teredo wrap an outside IPv4 address
    and some Pythons call them private: refused."""
    ip = ip_of(addr)
    if ip is not None and ip.version == 6 and (ip.sixtofour or ip.teredo):
        return False
    return ip is not None and not ip.is_global and not ip.is_multicast and not ip.is_unspecified


def is_loopback(addr):
    ip = ip_of(addr)
    return ip is not None and ip.is_loopback


def is_loopback_host(host):
    """A Host header that names this machine's loopback: 127.x, [::1] or localhost."""
    name = split_host(host)
    return name == "localhost" or is_loopback(name)


def lan_ipv4():
    """This PC's own LAN IPv4 addresses (no loopback, no link-local)."""
    out = []
    try:
        import ifaddr
        for a in ifaddr.get_adapters():
            for ip in a.ips:
                if isinstance(ip.ip, str) and is_lan(ip.ip) and not ip.ip.startswith(("127.", "169.254.")):
                    out.append(ip.ip)
    except Exception:
        pass
    return sorted(set(out), key=out.index)


def mdns_name(cfg):
    """The .local name this PC announces: "mdns_name" in config, else statspad-<computer name>."""
    raw = cfg.get("mdns_name") or "statspad-" + socket.gethostname()
    s = re.sub(r"[^a-z0-9-]+", "-", str(raw).lower()).strip("-")[:50]
    return s or "statspad"


def split_host(host):
    host = (host or "").strip().lower()
    if host.startswith("["):
        return host[1:host.find("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def host_ok(app, host):
    name = split_host(host)
    if not name:
        return False
    if ip_of(name) is not None:
        return True
    return name in app["host_names"]


def origin_ok(req):
    o = req.headers.get("Origin")
    if o is None:
        return True                                        # not a browser (CLI, tests); rebinding needs a browser
    u = urlsplit(o)
    return u.scheme in ("http", "https") and u.netloc.lower() == (req.host or "").lower()


def from_app(req):
    """A request from the installable app's page, for a route it may use."""
    return req.headers.get("Origin") == APP_ORIGIN and req.path in APP_PATHS


@web.middleware
async def guard(req, handler):
    app = req.app
    if not app["cfg"].get("allow_public") and not is_lan(req.remote):
        return web.Response(status=403, text="Statspad only answers on your local network.", headers=NO_STORE)
    if not host_ok(app, req.host):
        return web.Response(status=403, text="Unknown host name.", headers=NO_STORE)
    if from_app(req):
        cors = {"Access-Control-Allow-Origin": APP_ORIGIN, "Vary": "Origin"}
        if req.method == "OPTIONS":                        # the preflight for its JSON posts
            return web.Response(status=204, headers=dict(cors, **{"Access-Control-Allow-Methods": "GET, POST",
                                                                  "Access-Control-Allow-Headers": "Content-Type"}))
        try:
            res = await handler(req)
        except web.HTTPException as e:
            e.headers.update(cors)
            raise
        if not res.prepared:                               # a WebSocket has already sent its headers
            res.headers.update(cors)
        return res
    if (req.method != "GET" or req.path == "/ws" or req.path.startswith("/pc/")) and not origin_ok(req):
        return web.Response(status=403, text="Cross-site request refused.", headers=NO_STORE)
    return await handler(req)


# ---------- public: /hello and pairing ----------
def caps(app):
    cfg = app["cfg"]
    return {"media": app.get("media") is not None and cfg.get("media", True) is not False,
            "audio": bool(app.get("audio")), "windows": bool(app.get("wins")), "clipboard": bool(app.get("clip")),
            "remote": cfg.get("remote", True) is not False, "battery": app.get("battery") is not None,
            "assistant": (cfg.get("assistant") or {}).get("enabled", True) is not False,
            "voice": (cfg.get("voice") or {}).get("enabled", True) is not False,
            "macros": len(app["actions"]), "pairing": True}


def port_of(req):
    return req.app["rt"].get("port") or req.url.port or 80


def host_port(req):
    """The host and port the client asked for, from its Host header (what the screen's own probe URL said)."""
    raw = (req.host or "").strip().lower()
    name = split_host(raw)
    rest = raw[raw.rfind("]") + 1:] if raw.startswith("[") else raw if raw.count(":") == 1 else ""
    port = rest.rsplit(":", 1)[1] if ":" in rest else "80"
    return name, ports.digits(port) or 0          # a Host header is the client's text: ASCII digits only


def own_port(req):
    """The port this server listens on: the one it bound at start, else the socket this request came in on. Never
    the Host header (the client writes that). None when unknown."""
    p = req.app["rt"].get("port")
    if not p and req.transport is not None:
        sock = req.transport.get_extra_info("sockname")
        p = sock[1] if isinstance(sock, (tuple, list)) and len(sock) >= 2 and isinstance(sock[1], int) else None
    return p or None


def own_host(req, name, port):
    """True for an address or name that is this PC's own, at this server's own port (with two Statspads on one PC,
    neither signs for the other's port; a Host without a port means 80, as in the page's proof). Loopback only
    counts for a request from this PC, so a LAN device can't relay a screen's question with Host: 127.0.0.1 either."""
    app = req.app
    if port != own_port(req):
        return False
    ip = ip_of(name)
    if ip is not None and ip.is_loopback:
        return is_loopback(req.remote)
    bound = (app["cfg"].get("host") or "").lower()
    return name in app["host_names"] or name in lan_ipv4() or (bound not in ("", "0.0.0.0", "::") and name == bound)


def ladder_origin(req):
    """CORS only for the reconnect ladder: a page served by a Statspad from a LAN IP address or a .local name, on this
    port or one a Statspad page may have been saved on (8790-8799 and the ports this PC moved away from:
    ports.ladder_ports), or the installable app (APP_ORIGIN). Any other site (a public IP included) gets nothing it can read."""
    o = req.headers.get("Origin")
    if not o:
        return None
    if o == APP_ORIGIN:
        return o
    u = urlsplit(o)
    if u.scheme in ("http", "https") and u.netloc.lower() == (req.host or "").lower():
        return o                                       # this PC's own page (some browsers send Origin same-origin)
    try:
        port = u.port or 80
    except ValueError:
        return None
    h = (u.hostname or "").lower()
    if u.scheme == "http" and port in ports.ladder_ports(req.app["cfg"], port_of(req)) and \
            (is_lan(h) or h.endswith(".local")):
        return o                                       # a LAN address or .local name, never a public IP
    return None


async def hello_http(req):
    """Public facts for the reconnect ladder. With ?s=<screen id>&n=<nonce> it also proves this PC knows that screen,
    signed for the host and port the request was sent to (see pairing.py, step 5)."""
    app, p = req.app, req.app["pairing"]
    origin = ladder_origin(req)
    if req.headers.get("Origin") and not origin:
        return web.json_response({"app": "statspad", "v": __version__}, headers=NO_STORE)
    body = {"app": "statspad", "v": __version__, "id": p.device["id"], "name": p.device["name"],
            "host": app["mdns_host"], "port": port_of(req), "ips": lan_ipv4(), "caps": caps(app)}
    sid, nonce = req.query.get("s"), req.query.get("n")
    if sid and nonce:
        name, port = host_port(req)
        if own_host(req, name, port):
            proof = p.proof(sid, nonce, name, port)
            if proof:
                body["proof"] = proof
    an = req.query.get("a")
    if isinstance(an, str) and pairing.NONCE.fullmatch(an):
        name, port = host_port(req)                    # the CLI's check before it sends the admin key (cli.api)
        if own_host(req, name, port):
            body["admin_proof"] = pairing.hmac_hex(pairing.proof_key(app["admin_key"]),
                                                   "admin|%s|%s|%s" % (an, name, port))
    headers = dict(NO_STORE)
    if origin:
        headers.update({"Access-Control-Allow-Origin": origin, "Vary": "Origin"})
    return web.json_response(body, headers=headers)


async def read_json(req):
    try:
        b = await req.json()
    except (ValueError, UnicodeDecodeError):
        return {}
    return b if isinstance(b, dict) else {}


async def pair_submit(req):
    b = await read_json(req)
    status, body = req.app["pairing"].submit(b.get("code"), b.get("name"), req.remote)
    if status == 200:
        print("pairing: \"%s\" (%s) asks to pair; approve it on the PC" %
              (pairing.clean_name(b.get("name")), req.remote))
    return web.json_response(body, status=status, headers=NO_STORE)


async def pair_wait(req):
    b = await read_json(req)
    return web.json_response(req.app["pairing"].collect(b.get("request"), b.get("m")), headers=NO_STORE)


def pair_link(app, req, token):
    """The QR's link: http://<LAN IP>:<port>/p#t=<token>&a=<up to 2 more LAN IPs>&n=<name>.local&id=<device id>.
    Everything after # stays in the browser; the page proves the token and never sends it (pairing.submit_link)."""
    ips = lan_ipv4()
    port = port_of(req)
    first = ips[0] if ips else app["mdns_host"]
    frag = "t=" + token
    if ips[1:3]:
        frag += "&a=" + ",".join(ips[1:3])
    frag += "&n=%s&id=%s" % (app["mdns_host"], app["pairing"].device["id"])
    return "http://%s:%d/p#%s" % (first, port, frag)


def link_from_pc(req):
    """This PC itself: loopback, the address the connection came in on, or any of its LAN addresses."""
    return from_this_pc(req) or (ip_of(req.remote) is not None and str(ip_of(req.remote)) in lan_ipv4())


def first_owner(app):
    """Setup isn't done and no screen owns it yet: the next screen to pair becomes the owner (every permission)."""
    ob = app.get("onboard")
    return ob is not None and ob.state.owner is None and not ob.state.done


async def pair_link_submit(req):
    """POST /pair/link {"n": nonce, "m": HMAC(token, "link|" + n), "name"}: a screen opened the pairing link. Never
    from this PC itself (its browser would become a screen, or the owner, in one tap)."""
    app = req.app
    if link_from_pc(req) or not is_lan(req.remote):
        return web.json_response({"error": "pc", "message": "Open this link on the screen you want to pair, "
                                  "not on the PC."}, status=403, headers=NO_STORE)
    b = await read_json(req)
    status, body = app["pairing"].submit_link(b.get("n"), b.get("m"), b.get("name"), req.remote,
                                              need_click=first_owner(app))   # the owner always needs the click
    if status == 200:
        what = "paired by link" if body["status"] == "approved" else "asks to pair by link; approve it on the PC"
        print("pairing: \"%s\" (%s) %s" % (pairing.clean_name(b.get("name")), req.remote, what))
    return web.json_response(body, status=status, headers=NO_STORE)


async def pair_resume_submit(req):
    """POST /pair/resume {"n": handoff nonce, "s": the Safari screen's id, "c": the app's own nonce,
    "m": HMAC(h, "resume|" + n + "|" + c)}: the iOS Home Screen app opened with #h=&n=&s= and no key (pairing.py, 6).
    The same gate as /pair/link: never from this PC, only from the LAN; the address must be the Safari tab's. Nothing
    about h, the proof or the nonce is printed or sent back; every refusal is one generic answer."""
    app = req.app
    if link_from_pc(req) or not is_lan(req.remote):
        return web.json_response({"error": "pc", "message": "Open this link on the screen you want to pair, "
                                  "not on the PC."}, status=403, headers=NO_STORE)
    b = await read_json(req)
    status, body = app["pairing"].submit_resume(b.get("n"), b.get("s"), b.get("c"), b.get("m"), req.remote)
    if status == 200:
        body = dict(body, host=app["mdns_host"], ips=lan_ipv4()[:3])
        print("pairing: \"%s\" (%s) paired from its Safari tab (Home Screen app)" % (body["screen"]["name"], req.remote))
    return web.json_response(body, status=status, headers=NO_STORE)


# ---------- the PC side: loopback + admin key ----------
def admin_ok(req):
    given = req.headers.get("X-Statspad-Admin", "")
    return is_loopback(req.remote) and hmac.compare_digest(given.encode(), req.app["admin_key"].encode())


def admin(fn):
    async def wrapped(req):
        if not admin_ok(req):
            return web.json_response({"error": "PC only"}, status=403, headers=NO_STORE)
        b = await read_json(req) if req.method == "POST" else {}
        try:
            return web.json_response(await fn(req, b), headers=NO_STORE)
        except KeyError as e:
            return web.json_response({"error": str(e).strip("'\"")}, status=404, headers=NO_STORE)
        except (ValueError, TypeError) as e:
            return web.json_response({"error": str(e)}, status=400, headers=NO_STORE)
    return wrapped


@admin
async def pc_pair_start(req, b):
    """{"view", "fresh", "approve"}: the offer `statspad pair` shows (pairing.new_code). fresh false: the one live
    now, if any, so it doesn't cancel the QR setup or the app shows; approve: a link pairing waits for a decision
    here (the CLI asks for it when it was given permissions to grant)."""
    app, p = req.app, req.app["pairing"]
    c = p.new_code(approve=b.get("approve") is True, fresh=b.get("fresh") is not False, view=b.get("view"),
                   perms=b.get("perms"))
    port = port_of(req)
    bound = app["cfg"].get("host") or "0.0.0.0"
    hosts = ([bound] if bound not in ("0.0.0.0", "::") else lan_ipv4()[:1]) + [app["mdns_host"]]
    c["urls"] = ["http://%s:%d/p" % (h, port) for h in hosts]             # to type in; /p: no setup redirect
    c["link"] = pair_link(app, req, c.pop("token"))                       # the QR: pairs in one tap
    c["ask_first"] = p.ask_first
    c["first"] = first_owner(app)                                         # the first-run owner needs the click
    return c


@admin
async def pc_pair_pending(req, b):
    """?view=&offer=: the CLI's view and the offer it shows (kept alive while it asks). "offer": that offer if this
    view still holds it, else null (it rejoins with pair/start fresh false). "decided": requests decided lately,
    also in setup or the app, so the CLI hears about its own."""
    p, q = req.app["pairing"], req.query
    held = p.keep(q.get("view"), q.get("offer"))
    return {"pending": p.pending(), "joined": p.recent(), "offer": held, "live": p.link is not None,
            "approve": bool(p.link and p.link["approve"]), "decided": [dict(d) for d in p.decided]}


@admin
async def pc_pair_stop(req, b):
    """{"view"}: the CLI stopped waiting; the offer ends unless another pairing view still shows it."""
    req.app["pairing"].leave(b.get("view"))
    return {"ok": True}


@admin
async def pc_pair_dismiss(req, b):
    """{"id"}: the PC saw "<name> paired by link" (keep it); {"id", "undo": true}: unpair it again."""
    p, sid = req.app["pairing"], str(b.get("id", ""))
    if b.get("undo") is True:
        p.revoke(sid)
        print("pairing: undid the link pairing of %s" % sid)
    p.dismiss(sid)
    return {"joined": p.recent()}


@admin
async def pc_pair_ask(req, b):
    """{"on": bool}: "Ask me before a new device joins"."""
    req.app["pairing"].set_ask_first(b.get("on") is True)
    return {"ask_first": req.app["pairing"].ask_first}


@admin
async def pc_pair_decide(req, b):
    s = req.app["pairing"].decide(str(b.get("id", "")), b.get("approve") is True, b.get("perms"))
    if s:
        print("pairing: approved \"%s\" (%s) with %s" % (s["name"], s["id"], ", ".join(s["perms"])))
    return {"screen": s}


@admin
async def pc_screens(req, b):
    app = req.app
    online = sorted({s["screen"] for s in app["sessions"].values()})
    return {"device": app["pairing"].device, "host": app["mdns_host"], "screens": app["pairing"].list(),
            "online": online, "legacy_token": app["legacy"], "secrets": app["pairing"].secrets.where}


@admin
async def pc_revoke(req, b):
    req.app["pairing"].revoke(str(b.get("id", "")))
    print("pairing: revoked %s" % b.get("id"))
    return {"ok": True}


MCP_SECRET = "mcp"               # "<screen id>:<key>" of the AI client, read by `statspad mcp` (keychain, else file)
MCP_NAME = "AI client (MCP)"


@admin
async def pc_mcp_pair(req, b):
    """`statspad mcp pair`: a new identity for the AI client on this PC (any earlier one is revoked, and its
    connections close). Its key goes to the keychain only, never into the reply or a client config file."""
    app, p = req.app, req.app["pairing"]
    # Checked strictly before anything is revoked, so a refused request keeps the AI client that works. The body
    # must be a JSON object with at most "perms" (read_json turns anything else into {}, which isn't good enough
    # here). Only an omitted "perms" means view; a value that is there must be a non-empty list of allowed names,
    # so false, 0, "", [] or null are 400.
    try:
        raw = await req.json()
    except (ValueError, UnicodeDecodeError):
        raw = None
    if not isinstance(raw, dict) or set(raw) - {"perms"}:
        raise ValueError("the body must be a JSON object with only \"perms\"")
    perms = raw["perms"] if "perms" in raw else ["view"]
    if not isinstance(perms, list) or not perms or \
            not all(isinstance(x, str) and x in pairing.MCP_PERMS for x in perms):
        raise ValueError("perms must be a list of %s" % " and ".join(pairing.MCP_PERMS))
    for s in [s for s in p.list() if s["kind"] == "mcp"]:
        p.revoke(s["id"])
    key, s = p.add_screen(MCP_NAME, perms, "127.0.0.1", kind="mcp")
    p.secrets.put(MCP_SECRET, "%s:%s" % (s["id"], key))
    print("pairing: AI client (MCP) paired as %s with %s" % (s["id"], ", ".join(s["perms"])))
    return {"screen": s, "module_on": modules.is_on(app, "mcp")}


def forget_mcp(app, sid):
    """A revoked AI client: its stored key goes too (it no longer signs in either way)."""
    st = app["pairing"].secrets
    try:
        v = st.peek(MCP_SECRET)
        if v and v.split(":", 1)[0] == sid:
            st.drop(MCP_SECRET)
    except pairing.KeychainUnavailable as e:
        print("The revoked AI client's stored key couldn't be removed: %s" % e)


@admin
async def pc_rename(req, b):
    req.app["pairing"].rename(str(b.get("id", "")), b.get("name"))
    return {"ok": True}


@admin
async def pc_perms(req, b):
    req.app["pairing"].set_perms(str(b.get("id", "")), b.get("perms"))
    return {"ok": True}


# ---------- WebSocket sessions ----------
def from_this_pc(req):
    """The peer is this PC: a loopback address, or the very address the connection arrived on (a server bound to
    one LAN address sees `statspad mcp` connect from that address). Another machine can't be either."""
    if is_loopback(req.remote):
        return True
    sock = req.transport.get_extra_info("sockname") if req.transport is not None else None
    local = ip_of(sock[0]) if sock else None
    return local is not None and local == ip_of(req.remote)


async def sign_in(app, ws, req):
    """Challenge-response: send a fresh nonce, wait for {"type": "auth", "sid": ..., "mac": HMAC(key, "auth|" +
    nonce)}. The key itself never crosses the network here. Returns the screen, or None after telling the page why.
    With ?s=<screen id>&c=<page nonce> the challenge also carries the /hello proof for this host and port, on this
    very connection: the page answers (and later drops its key on "unpaired") only when this server proved it is the
    PC it paired with, so another Statspad that took the old address can't make it forget its key."""
    p = app["pairing"]
    nonce = secrets.token_hex(16)
    first = {"type": "challenge", "n": nonce, "id": p.device["id"]}
    sid, cn = req.query.get("s"), req.query.get("c")
    if sid and cn:
        name, port = host_port(req)
        if own_host(req, name, port):
            proof = p.proof(sid, cn, name, port)
            if proof:
                first["proof"] = proof
    await ws.send_json(first)
    try:
        m = await ws.receive(timeout=AUTH_WAIT)
    except asyncio.TimeoutError:
        m = None
    msg = None
    if m is not None and m.type == WSMsgType.TEXT:
        try:
            msg = json.loads(m.data)
        except ValueError:
            msg = None
    s = None
    if isinstance(msg, dict) and msg.get("type") == "auth":
        s = p.authenticate(msg.get("sid"), nonce, msg.get("mac"), req.remote)
    if s and p.kind(s) == "mcp" and not from_this_pc(req):
        # an AI client lives on this PC (`statspad mcp`): its key, copied to another machine, gets nothing
        await ws.send_json({"type": "auth", "ok": False, "error": "this PC only"})
        await ws.close(code=4403)
        return None
    if s and p.kind(s) == "mcp" and not modules.is_on(app, "mcp"):
        # an AI client while "AI clients (MCP)" is off in setup: a right key, but no session at all
        await ws.send_json({"type": "auth", "ok": False, "error": "module off"})
        await ws.close(code=4403)
        return None
    if not s:
        wait = p.key_ip.blocked(req.remote)
        if not ws.closed:
            await ws.send_json({"type": "auth", "ok": False, "error": "locked" if wait else "unpaired",
                                "retry": wait, "legacy": app["legacy"]})
            await ws.close(code=4401)
        return None
    ticket = secrets.token_urlsafe(16)
    app["sessions"][ws] = {"screen": s["id"], "ticket": ticket, "kind": p.kind(s), "ip": req.remote}
    app["tickets"][ticket] = ws
    p.touch(s["id"], req.remote)
    parent = p.complete_handoff(s["id"])      # a Home Screen app that took over from a Safari tab: that tab goes now
    if parent:
        ob = app.get("onboard")
        if ob is not None and ob.state.owner == parent:
            ob.state.owner = s["id"]              # the owner screen moves with it
            ob.state.save()
        print("pairing: \"%s\" (%s) took over from its Safari tab (%s)" % (s["name"], s["id"], parent))
    await ws.send_json({"type": "auth", "ok": True, "ticket": ticket, "screen": p.public(s), "device": p.device})
    return s


def end_session(app, ws):
    sess = app["sessions"].pop(ws, None)
    if sess:
        app["tickets"].pop(sess["ticket"], None)


def module_off(app, ws):
    """An AI client's session while "AI clients (MCP)" is off: it may do nothing (read live, like permissions)."""
    sess = app["sessions"].get(ws)
    return bool(sess) and sess.get("kind") == "mcp" and not modules.is_on(app, "mcp")


def sender(app, ws):
    """Who a message comes from, for the to-do list's "by" (todo.BY): "mcp" for an AI client, "owner" for the screen
    that ran setup, else "screen". Read from the session on the PC, never from the message."""
    sess = app["sessions"].get(ws) or {}
    if sess.get("kind") == "mcp":
        return "mcp"
    owner = app["onboard"].state.owner if "onboard" in app else None
    return "owner" if owner and sess.get("screen") == owner else "screen"


def allows(app, ws, perm):
    sess = app["sessions"].get(ws)
    if not sess or module_off(app, ws):
        return False
    return perm is None or app["pairing"].allowed(sess["screen"], perm)


def ticket_ok(req, perm="view"):
    ws = req.app["tickets"].get(req.query.get("t", ""))
    return ws is not None and allows(req.app, ws, perm)


async def kick(app, sid):
    """A revoked screen: close every session it has, now."""
    for ws, sess in list(app["sessions"].items()):
        if sess["screen"] == sid:
            end_session(app, ws)
            app["clients"].discard(ws)
            try:
                await ws.send_json({"type": "revoked"})
                await ws.close(code=4403)
            except Exception:
                pass


def setup(app, cfg, data_dir, secret_store=None):
    st = secret_store or pairing.Secrets(data_dir, use_keyring=cfg.get("keyring", True) is not False)
    app["secrets_note"] = st.import_file()           # an old .secrets.json moves into the keychain (main prints it)
    st.get("pepper")                                  # read both keys now: a keychain error stops the start here
    app["pairing"] = p = pairing.Pairing(data_dir, st)
    app["admin_key"] = st.get("admin")
    if st.keys_in_file:
        st.peek(MCP_SECRET)                           # macOS: copy it out of the keychain now, with the other two
    app["legacy"] = pairing.legacy_token(cfg, data_dir)
    app["sessions"], app["tickets"] = {}, {}
    app["mdns_host"] = mdns_name(cfg) + ".local"
    me = socket.gethostname().lower()
    app["host_names"] = {"localhost", app["mdns_host"], me, me + ".local"} | \
        {str(h).lower() for h in cfg.get("hosts", []) if isinstance(h, str)}
    p.on_revoke.append(lambda sid: asyncio.ensure_future(kick(app, sid)))
    p.on_revoke.append(lambda sid: forget_mcp(app, sid))
    app.middlewares.append(guard)
    r = app.router
    r.add_get("/hello", hello_http)
    r.add_post("/pair", pair_submit)
    r.add_post("/pair/wait", pair_wait)
    r.add_post("/pair/link", pair_link_submit)
    r.add_post("/pair/resume", pair_resume_submit)
    r.add_post("/pc/api/pair/start", pc_pair_start)
    r.add_get("/pc/api/pair/pending", pc_pair_pending)
    r.add_post("/pc/api/pair/decide", pc_pair_decide)
    r.add_post("/pc/api/pair/dismiss", pc_pair_dismiss)
    r.add_post("/pc/api/pair/ask", pc_pair_ask)
    r.add_post("/pc/api/pair/stop", pc_pair_stop)
    r.add_get("/pc/api/screens", pc_screens)
    r.add_post("/pc/api/screens/revoke", pc_revoke)
    r.add_post("/pc/api/screens/rename", pc_rename)
    r.add_post("/pc/api/screens/perms", pc_perms)
    r.add_post("/pc/api/mcp/pair", pc_mcp_pair)
