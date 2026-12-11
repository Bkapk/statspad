# SPDX-License-Identifier: AGPL-3.0-or-later
"""First-run setup: the /setup page and its API under /setup/api (contract: docs/setup-api.md in the project folder).

Who may call the API:
- this PC itself: a loopback client that also asked for a loopback host (127.0.0.1, localhost, [::1]). Before setup
  is done that is enough; afterwards it also needs the admin key, or a local session: from the one-time link that
  `statspad setup` opens (/setup/open?t=..., 2 min, once), setup's Finish on this PC (/app/open) or the tray
  window's owner token (/app/api/session). A local session is never a cookie: browsers send cookies to
  every port on 127.0.0.1, where another Windows account may listen. The link lands on /setup#s=<token> (or /app);
  the page keeps the token in sessionStorage, which is per origin, port included, and sends it in
  X-Statspad-Session. It ends after LOCAL_IDLE without a request, and after APP_TTL (the app page) or SESSION_TTL;
- a screen's setup session (cookie sp_setup, HttpOnly, SameSite=Strict, in memory; 30 min from sign-in, never extended, only
  from the address it was given to, and only while its screen still has admin). A tablet gets one on first run
  with the one-time setup code (`statspad` prints it, the PC's own /setup page shows it), which also pairs that
  tablet as the owner screen with every permission. After setup, a paired screen with `admin` signs in with a
  challenge-response (HMAC of a server nonce with its key, as on the WebSocket).
Every POST also needs the header X-Statspad-Setup: 1 (another site's page can't send it without a CORS preflight).

What is stored where:
- setup.json (data folder): non-secrets only: done, modules, AI provider/model/CLI, weather source, owner screen id.
- The OS keychain (pairing.Secrets): the calendar link and API keys. Never in config.json, settings.json, a log or
  .secrets.json, and never in a response: the API answers with booleans. With no working keychain they can't be
  saved: 503 no_keychain, and state.keychain is false so the page can say why up front.
- settings.json (through Settings): pages and Home tiles for the chosen modules, the weather location, the CLI engine.
- config.json: macro buttons picked from the templates (the server's allowlist; written atomically).
"""
import asyncio
import hmac
import json
import os
import re
import secrets
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from . import access, feeds, macros, modules, pairing, paths, platform, ports, settings, shell

SESSION_TTL = 1800               # s from sign-in, never extended
CHALLENGE_TTL = 60
CODE_TTL = 600                   # s a setup code lives; then the PC shows (and the terminal prints) a new one
CODE_MAX_FAILS = 10              # wrong guesses (from any address) that burn the current code
LINK_TTL = 120                   # s a one-time `statspad setup` link works
COOKIE = "sp_setup"              # screens' setup sessions only; this PC's local sessions use SESSION_HEADER
SESSION_HEADER = "X-Statspad-Session"
LOCAL_IDLE = 1800                # s a local session lives without a request (the tray window signs in again itself)
APP_TTL = 8 * 3600               # s a local session of the app page lives at most, used or not
CSRF_HEADER = "X-Statspad-Setup"
OLLAMA = "http://127.0.0.1:11434/api/tags"

# The modules (pages, tiles, background work) live in modules.REGISTRY; setup only stores which are on.
MODULE_IDS = modules.IDS
OFF_BY_DEFAULT = modules.OFF_BY_DEFAULT
PROVIDERS = ("none", "ollama", "openai", "anthropic", "cli")
KEYED = {"openai": "key_openai", "anthropic": "key_anthropic"}
COMING_SOON = ()             # W6: Statsy answers through every provider; the field stays (empty) for older pages
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")
CLIS = (("claude", "Claude Code"), ("codex", "Codex"))
DEVICE_PLACE = "Current location"

# Safe example buttons only: media and volume keys, Lock PC, a few harmless shortcuts and the OS's own apps. The set
# comes from the host OS (templates_for): the first run of a Mac gets Mac shortcuts, never Windows ones.
WIN_TEMPLATES = [
    {"id": "prev", "label": "Previous", "group": "Media", "icon": "prev", "type": "media", "key": "prev"},
    {"id": "play_pause", "label": "Play / Pause", "group": "Media", "icon": "play", "type": "media", "key": "play_pause"},
    {"id": "next", "label": "Next", "group": "Media", "icon": "next", "type": "media", "key": "next"},
    {"id": "vol_down", "label": "Volume Down", "group": "Media", "icon": "vol_down", "type": "volume", "key": "down"},
    {"id": "vol_up", "label": "Volume Up", "group": "Media", "icon": "vol_up", "type": "volume", "key": "up"},
    {"id": "mute", "label": "Mute", "group": "Media", "icon": "mute", "type": "volume", "key": "mute"},
    {"id": "lock", "label": "Lock PC", "group": "Shortcuts", "icon": "lock", "type": "lock"},
    {"id": "taskmgr", "label": "Task Manager", "group": "Shortcuts", "icon": "activity", "type": "hotkey",
     "keys": "ctrl+shift+esc"},
    {"id": "snip", "label": "Screenshot", "group": "Shortcuts", "icon": "screenshot", "type": "hotkey",
     "keys": "win+shift+s"},
    {"id": "desktop", "label": "Show Desktop", "group": "Shortcuts", "icon": "keyboard", "type": "hotkey", "keys": "win+d"},
    {"id": "notepad", "label": "Notepad", "group": "Apps", "icon": "app", "type": "launch", "path": "notepad.exe",
     "args": []},
    {"id": "explorer", "label": "Explorer", "group": "Apps", "icon": "folder", "type": "launch", "path": "explorer.exe",
     "args": []},
    {"id": "calc", "label": "Calculator", "group": "Apps", "icon": "app", "type": "launch", "path": "calc.exe",
     "args": []},
]
_MEDIA = WIN_TEMPLATES[:6]                    # media x3, volume x3: the same on every OS
MAC_TEMPLATES = [dict(t, platform="mac") for t in _MEDIA] + [
    {"id": "lock", "label": "Lock Screen", "group": "Shortcuts", "icon": "lock", "type": "lock", "platform": "mac"},
    {"id": "screenshot", "label": "Screenshot", "group": "Shortcuts", "icon": "screenshot", "type": "hotkey",
     "keys": "cmd+shift+4", "platform": "mac"},
    {"id": "spotlight", "label": "Spotlight", "group": "Shortcuts", "icon": "keyboard", "type": "hotkey",
     "keys": "cmd+space", "platform": "mac"},
    {"id": "mission", "label": "Mission Control", "group": "Shortcuts", "icon": "keyboard", "type": "hotkey",
     "keys": "ctrl+up", "platform": "mac"},
]
LINUX_TEMPLATES = [dict(t, platform="any") for t in _MEDIA]


def templates_for(plat=None):
    """The example buttons of an OS (sys.platform value; default this host)."""
    plat = plat or sys.platform
    return MAC_TEMPLATES if plat == "darwin" else WIN_TEMPLATES if plat == "win32" else LINUX_TEMPLATES


TEMPLATES = templates_for()
TEMPLATE_IDS = [t["id"] for t in TEMPLATES]


class Fail(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


# ---------- non-secret state (setup.json) ----------
class State:
    # An older "auto_update" key (the server's own "Install updates automatically", gone: only the tray app's updater
    # is left, and it never restarts on its own) is ignored and dropped at the next save.
    FIELDS = ("done", "modules", "provider", "model", "cli", "weather_source", "weather_region", "owner")

    def __init__(self, data_dir):
        self.file = Path(data_dir) / "setup.json"
        self.existed = self.file.exists()
        try:
            d = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d = d if isinstance(d, dict) else {}
        mods = d.get("modules") if isinstance(d.get("modules"), dict) else {}
        self.done = d.get("done") is True
        self.modules = {m: mods[m] for m in MODULE_IDS if isinstance(mods.get(m), bool)}
        self.provider = d.get("provider") if d.get("provider") in PROVIDERS else "none"
        self.model = d.get("model") if isinstance(d.get("model"), str) else ""
        self.cli = d.get("cli") if d.get("cli") in dict(CLIS) else ""
        self.weather_source = d.get("weather_source") if d.get("weather_source") in ("device", "search") else "default"
        self.weather_region = d.get("weather_region") if isinstance(d.get("weather_region"), str) else ""
        self.owner = d.get("owner") if isinstance(d.get("owner"), str) else None

    def save(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        body = {k: getattr(self, k) for k in self.FIELDS}
        body["updated"] = int(time.time())
        paths.write_atomic(self.file, json.dumps(body, indent=1))


# ---------- autostart: the installed app's tray entry (shell.ShellAutostart); from source platform.features().autostart()
# (Windows: cli.TaskAutostart; macOS: the LaunchAgent) ----------
# get() and set(on) return a platform.Op: ok, absent (verified) or failed(reason). A stand-in under
# STATSPAD_FAKE_PC, and tests swap in their own.
class FakeAutostart:
    def __init__(self):
        self.on = False

    def get(self):
        return platform.ok() if self.on else platform.absent()

    def set(self, on):
        was, self.on = self.on, bool(on)
        return platform.ok() if on or was else platform.absent()


def fake_pc():
    return bool(os.environ.get("STATSPAD_FAKE_PC"))


def ollama_models():
    """Ollama on this PC, if it runs: its model names. A short local request, nothing leaves the PC."""
    try:
        with urllib.request.urlopen(OLLAMA, timeout=0.8) as r:
            d = json.loads(r.read(200000).decode("utf-8", "replace"))
        return {"found": True, "models": [m.get("name") for m in d.get("models", []) if m.get("name")][:20]}
    except Exception:
        return {"found": False, "models": []}


class Onboard:
    def __init__(self, app, data_dir, cfg_path):
        self.app = app
        self.state = State(data_dir)
        self.cfg_path = Path(cfg_path)
        self.sessions = {}                   # token -> {"exp", "kind", "sid", "ip", "seen"}
        self.challenges = {}                 # nonce -> expiry
        self.links = {}                      # one-time link token -> (expiry, "setup" | "app")
        self.clock = time.time
        self.code = None
        self.code_exp = 0
        self.code_fails = 0
        self.on_new_code = None              # main(): prints each new code, only to a terminal
        self.code_ip = pairing.Limiter(5, 600, 600, 3600)
        self.code_all = pairing.Limiter(30, 600, 60, 60)
        self.autostart = FakeAutostart() if fake_pc() else shell.autostart() or platform.features().autostart()
        self.detect_ollama = ollama_models
        self._ollama = (0, None)

    # -- first run --
    def start(self):
        """At server start: an install that already has paired screens (W2) skips the wizard."""
        if not self.state.existed and self.app["pairing"].screens and not self.state.done:
            self.state.done = True
            self.state.save()
        if not self.state.done:
            self.new_code()

    def new_code(self):
        """Only for someone at the PC: first-run start, opening the PC's own setup page, its "New code" button, or
        `statspad setup`. Never by itself: an expired, used or burned code leaves no code at all."""
        self.code = "%06d" % secrets.randbelow(10 ** 6)
        self.code_exp = self.clock() + CODE_TTL
        self.code_fails = 0
        if self.on_new_code:
            self.on_new_code(self.code)
        return self.code

    def current_code(self):
        """The live setup code, or None (setup done, or the code expired, was used or was burned)."""
        if self.state.done:
            self.code = None
        elif self.code is not None and self.clock() >= self.code_exp:
            self.code = None
            print("setup: the setup code expired; open the setup page on the PC for a new one")
        return self.code

    def wrong_code(self):
        """One more wrong guess at the current code; the tenth burns it (no new code until someone at the PC asks)."""
        self.code_fails += 1
        if self.code_fails >= CODE_MAX_FAILS and self.code is not None:
            self.code = None
            print("setup: %d wrong setup codes; the code was thrown away (open the setup page on the PC for a new one)"
                  % CODE_MAX_FAILS)

    def finish(self):
        self.state.done = True
        self.state.save()
        self.code = None

    # -- who is asking --
    def _session(self, tok):
        """The live session for this token, or None. Drops expired ones first (local ones also after LOCAL_IDLE)."""
        now = self.clock()
        for t, v in list(self.sessions.items()):
            if v["exp"] <= now or (v["kind"] == "local" and now - v["seen"] >= LOCAL_IDLE):
                del self.sessions[t]
        tok = (tok or "").encode("utf-8", "replace")
        hit = None
        for t, v in self.sessions.items():
            if hmac.compare_digest(t.encode(), tok):
                hit = v
        return hit

    def who(self, req):
        """("local", None), (kind, screen id) for a live session, or None.
        This PC (a loopback client asking for a loopback host) is "local" with nothing more only until setup is done.
        After that it also needs the admin key (X-Statspad-Admin, as the CLI sends), or a local session token in
        X-Statspad-Session (never a cookie: see the module docstring), so another local user or process gets nothing.
        Screens sign in with the sp_setup cookie, bound to their own address."""
        loop = access.is_loopback(req.remote) and access.is_loopback_host(req.host)
        if loop and (not self.state.done or access.admin_ok(req)):
            return "local", None
        if SESSION_HEADER in req.headers:                 # this PC's page: the header alone, and only a local session
            s = self._session(req.headers.get(SESSION_HEADER))
            if not s or s["kind"] != "local" or not loop or s["ip"] != req.remote:
                return None
            s["seen"] = self.clock()
            return "local", None
        s = self._session(req.cookies.get(COOKIE, ""))
        if not s or s["kind"] == "local" or s["ip"] != req.remote:   # a cookie never carries a local session;
            return None                                   # a copied cookie from another address counts for nothing
        p = self.app["pairing"]
        if s["sid"] not in p.screens or not p.allowed(s["sid"], "admin"):
            return None                                   # revoked, or admin taken away (owner screens too)
        return s["kind"], s["sid"]

    def open_session(self, resp, kind, sid, ip, app_page=False):
        """A new session; returns its token. A screen's (kind "owner" or "admin") goes to resp as the sp_setup cookie.
        A local one (this PC) is never a cookie: the caller hands the token to the page (a #s= fragment or a JSON
        answer), which sends it in X-Statspad-Session. app_page: a local session for the app page lives up to
        APP_TTL instead of SESSION_TTL; local sessions also end after LOCAL_IDLE without a request."""
        tok = secrets.token_urlsafe(24)
        if len(self.sessions) > 256:
            self.sessions.pop(next(iter(self.sessions)))
        ttl = APP_TTL if app_page and kind == "local" else SESSION_TTL
        now = self.clock()
        self.sessions[tok] = {"exp": now + ttl, "kind": kind, "sid": sid, "ip": ip, "seen": now}
        if kind != "local":
            resp.set_cookie(COOKIE, tok, max_age=ttl, path="/setup", httponly=True, samesite="Strict")
        return tok

    def new_link(self, where="setup"):
        """A one-time token (LINK_TTL s) for /setup/open, or with where="app" for /app/open: minted for the CLI with
        the admin key, or by setup's Finish on this PC. Each works only at the page it was made for."""
        now = self.clock()
        for t in [t for t, (exp, _w) in self.links.items() if exp <= now]:
            del self.links[t]
        while len(self.links) >= 16:
            self.links.pop(next(iter(self.links)))
        tok = secrets.token_urlsafe(24)
        self.links[tok] = (now + LINK_TTL, where)
        return tok

    def use_link(self, tok, where="setup"):
        hit = None
        for t in list(self.links):
            if isinstance(tok, str) and hmac.compare_digest(t.encode(), tok.encode()):
                hit = t
        exp, made_for = self.links.pop(hit, (0, None)) if hit else (0, None)
        return made_for == where and exp > self.clock()

    # -- modules --
    def support(self):
        """None for each module that works here, else the reason it can't be turned on."""
        return {m.id: modules.support(self.app, m) for m in modules.REGISTRY}

    def module_on(self, mid):
        return modules.is_on(self.app, mid)

    def modules(self):
        sup = self.support()
        return [{"id": m.id, "name": m.name, "desc": m.desc, "on": self.module_on(m.id), "supported": sup[m.id] is None,
                 "reason": sup[m.id] or ""} for m in modules.REGISTRY]

    # -- secrets the user enters --
    def calendar_url(self):
        """config.json's calendar_url (written by hand) wins; else the link saved in setup (keychain)."""
        return (self.app["cfg"].get("calendar_url") or "").strip() or \
            (self.app["pairing"].secrets.peek("calendar_url") or "")

    def ollama(self):
        t, v = self._ollama
        if v is None or time.time() - t > 10:
            v = self.detect_ollama()
            self._ollama = (time.time(), v)
        return v


def layout(current_pages, current_home, on, was_on=None):
    """Pages and Home tiles for the chosen modules. Keeps the user's order; leaves pages and tiles no module owns
    (Home, Settings) alone. Removes what only modules now off own. Adds back, where it sits in the default order, only
    what a module just turned on owns (on - was_on; every module on when was_on is None): a page or tile the user
    removed stays removed when some other module is toggled."""
    was_on = set() if was_on is None else set(was_on)
    want_p, own_p, want_t, own_t, add_p, add_t = set(), set(), set(), set(), set(), set()
    for m in modules.REGISTRY:
        own_p.update(m.pages)
        own_t.update(m.tiles)
        if m.id in on:
            want_p.update(m.pages)
            want_t.update(m.tiles)
            if m.id not in was_on:
                add_p.update(m.pages)
                add_t.update(m.tiles)
    pages = [p for p in current_pages if p not in own_p or p in want_p]
    for i, p in enumerate(settings.PAGES):
        if p in add_p and p not in pages:
            before = [q for q in settings.PAGES[:i] if q in pages]
            pages.insert(pages.index(before[-1]) + 1 if before else 0, p)
    home = [t for t in current_home if t["id"] not in own_t or t["id"] in want_t]
    order = [i for i, _z in settings.HOME]
    for tid, size in settings.HOME:
        if tid in add_t and tid not in [t["id"] for t in home]:
            before = [t["id"] for t in home if t["id"] in order and order.index(t["id"]) < order.index(tid)]
            at = max([k for k, t in enumerate(home) if t["id"] in before], default=-1) + 1
            home.insert(at, settings.tile(tid, size))
    for m in modules.REGISTRY:                   # a module's own tile (not in the default Home): added at the end
        for tid in m.tile_sizes:
            if tid in add_t and tid not in [t["id"] for t in home]:
                home.append(settings.tile(tid, settings.TILES[tid][0]))
    return pages, home


def clean_ics(url):
    u = url.strip() if isinstance(url, str) else ""
    msg = "Paste the calendar's private address (an https:// or webcal:// link)"
    if not u or len(u) > 2048 or any(c.isspace() or ord(c) < 32 for c in u):
        raise Fail(400, "bad_url", msg)
    if u.lower().startswith("webcal://"):
        u = "https://" + u[len("webcal://"):]
    p = urlsplit(u)
    if p.scheme != "https" or not p.hostname:
        raise Fail(400, "bad_url", msg)
    return u


def clean_key(key):
    k = key.strip() if isinstance(key, str) else ""
    if not 20 <= len(k) <= 300 or not re.fullmatch(r"[\x21-\x7e]+", k):
        raise Fail(400, "bad_key", "That doesn't look like an API key")
    return k


def write_actions(cfg_path, cfg_now, ids):
    """Picked templates replace the untouched template buttons; buttons written by hand, and template buttons that were
    edited in the macro editor, stay as they are. The assistant keeps only buttons that still exist. Returns the new
    config."""
    try:
        cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = json.loads(json.dumps(cfg_now))
    stock = [dict(t) for t in TEMPLATES]
    custom = [a for a in cfg.get("actions", []) if isinstance(a, dict) and a not in stock]   # not a stock template
    have = {a.get("id") for a in custom}
    cfg["actions"] = [t for t in stock if t["id"] in ids and t["id"] not in have] + custom
    keep = {a.get("id") for a in cfg["actions"]}
    a = cfg.get("assistant")
    if isinstance(a, dict) and isinstance(a.get("actions"), list):
        a["actions"] = [i for i in a["actions"] if i in keep]
    p = Path(cfg_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    paths.write_atomic(p, json.dumps(cfg, indent=2, ensure_ascii=False))
    return cfg


def lan_url(app, req):
    ips = access.lan_ipv4()
    return "http://%s:%d/" % (ips[0] if ips else app["mdns_host"], access.port_of(req))


def os_name():
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")


# ---------- the API ----------
async def state_body(app, req, who):
    ob, p, st = app["onboard"], app["pairing"], app["onboard"].state
    if who is None:
        return {"setup_done": st.done, "is_local": False, "needs_code": not st.done, "needs_signin": st.done,
                "host": {"name": p.device["name"]}}
    kind, _sid = who
    # Task Scheduler / launchctl answer on a worker thread; "unknown" (null + the reason) is never shown as off
    auto = await asyncio.get_running_loop().run_in_executor(None, ob.autostart.get)
    loc = app["settings"].get("location") or {}
    sec = p.secrets
    body = {
        "setup_done": st.done, "is_local": kind == "local", "needs_code": False, "needs_signin": False,
        "session": kind,
        "host": {"name": p.device["name"], "hostname": app["mdns_host"], "os": os_name(), "lan_url": lan_url(app, req),
                 "port": access.port_of(req),
                 # PORT-3: outside 8790-8799 a screen can't find the PC by itself; setup shows the address to type
                 "port_outside": not ports.FIRST <= access.port_of(req) <= ports.LAST,
                 # set on purpose (STATSPAD_PORT / --port): setup must not say the usual ports were busy
                 "port_forced": bool(app.get("rt", {}).get("port_forced"))},
        "modules": ob.modules(),
        "weather": {"name": loc.get("name", ""), "region": st.weather_region, "lat": loc.get("lat"),
                    "lon": loc.get("lon"), "source": st.weather_source},
        "keychain": sec.where == "keychain",          # false: calendar link and API keys can't be saved (no_keychain)
        "calendar": {"set": bool(ob.calendar_url())},
        "assistant": {"name": "Statsy", "provider": st.provider, "model": st.model, "cli": st.cli,
                      "coming_soon": list(COMING_SOON),
                      "key_set": {k: bool(sec.peek(n)) for k, n in KEYED.items()},
                      "detected": {"ollama": ob.ollama(),
                                   "cli": [{"id": i, "name": n, "found": bool(cli_path(app, i))} for i, n in CLIS]}},
        "macro_templates": [{"id": t["id"], "name": t["label"], "icon": t["icon"], "group": t["group"]}
                            for t in TEMPLATES],
        "macros": [i for i in TEMPLATE_IDS if i in app["actions"]],
        "autostart": True if auto.is_ok else False if auto.is_absent else None,
        "autostart_error": auto.reason if auto.is_failed else None,
        "screens": [{"id": s["id"], "name": s["name"], "owner": s["id"] == st.owner, "perms": s["perms"]}
                    for s in p.list()],
        "perms": list(pairing.PERMS), "default_perms": list(pairing.DEFAULT_PERMS),
        "updates": dict(app["updates"].view(), on=ob.module_on("updates")),
    }
    if kind == "local" and not st.done:
        code = ob.current_code()                              # null: expired, used or burned (POST setup/api/code)
        body["setup_code"] = code
        body["setup_code_expires_in"] = max(0, int(ob.code_exp - ob.clock())) if code else 0
    return body


def cli_path(app, cli_id):
    a = app["assistant"]
    return a.exe if cli_id == "claude" else a.codex


def api(open_to_all=False):
    """Access check (PC or session), CSRF header on POST, JSON in and out, Fail -> {"error", "message"}."""
    def deco(fn):
        async def wrapped(req):
            app = req.app
            try:
                if req.method == "POST" and req.headers.get(CSRF_HEADER) != "1":
                    raise Fail(403, "csrf", "Refused: this request didn't come from the setup page.")
                who = app["onboard"].who(req)
                if who is None and not open_to_all:
                    raise Fail(401, "locked", "Enter the setup code, or sign in from a screen with admin.")
                b = await access.read_json(req) if req.method == "POST" else {}
                out = await fn(req, b, who)
                return out if isinstance(out, web.StreamResponse) else web.json_response(out, headers=access.NO_STORE)
            except Fail as e:
                return web.json_response(dict({"error": e.code, "message": e.message}, **e.extra), status=e.status,
                                         headers=access.NO_STORE)
            except KeyError as e:
                return web.json_response({"error": "not_found", "message": str(e).strip("'\"")}, status=404,
                                         headers=access.NO_STORE)
            except (ValueError, TypeError) as e:
                return web.json_response({"error": "bad_input", "message": str(e)}, status=400,
                                         headers=access.NO_STORE)
        return wrapped
    return deco


async def setup_page(req):
    f = paths.web_dir() / "setup.html"
    if not f.is_file():
        return web.Response(status=503, text="The setup page isn't installed.", headers=access.NO_STORE)
    ob = req.app["onboard"]
    who = ob.who(req)
    if who and who[0] == "local" and not ob.state.done and ob.current_code() is None:
        ob.new_code()                                      # someone opened the setup page on the PC itself
    return web.FileResponse(f, headers={"Cache-Control": "no-store"})


@api()
async def api_new_code(req, b, who):
    """POST /setup/api/code: the PC page's "New code" button. Only the PC itself, only before setup is done."""
    ob = req.app["onboard"]
    if who[0] != "local":
        raise Fail(403, "pc_only", "Only the PC itself can show a new setup code.")
    if ob.state.done:
        raise Fail(403, "setup_done", "Setup is already done.")
    ob.new_code()
    return await state_body(req.app, req, who)


@api(open_to_all=True)
async def api_state(req, b, who):
    return await state_body(req.app, req, who)


@api(open_to_all=True)
async def api_unlock(req, b, who):
    app, ob = req.app, req.app["onboard"]
    if ob.state.done:
        raise Fail(403, "setup_done", "Setup is already done. Sign in from a screen with admin.")
    if who and who[0] == "local":
        raise Fail(400, "not_needed", "This is the PC itself: no code needed.")
    ip = req.remote
    wait = max(ob.code_ip.blocked(ip), ob.code_all.blocked("*"))
    if wait:
        raise Fail(429, "locked_out", "Too many wrong codes. Try again in %d s." % wait, retry=wait)
    code, cur = b.get("code"), ob.current_code()
    if not cur:                                            # expired, used or burned: only the PC can make a new one
        ob.code_ip.fail(ip)
        ob.code_all.fail("*")
        raise Fail(403, "no_code", "There's no setup code right now. On the PC, open the setup page (or run "
                   "`statspad setup`) to show a new one.")
    if not isinstance(code, str) or not hmac.compare_digest(code.strip().encode()[:12], cur.encode()):
        ob.code_ip.fail(ip)
        ob.code_all.fail("*")
        ob.wrong_code()
        raise Fail(403, "bad_code", "That isn't the setup code shown on the PC.")
    ob.code_ip.ok(ip)
    ob.code = None                                         # one use; the PC asks for the next one
    p = app["pairing"]
    key, s = p.add_screen(b.get("name") or "Owner's screen", list(pairing.PERMS), ip)
    ob.state.owner = s["id"]
    ob.state.save()
    print("setup: \"%s\" (%s) unlocked setup with the code and is paired as the owner screen" % (s["name"], ip))
    resp = web.json_response({"ok": True, "key": key, "screen": s}, headers=access.NO_STORE)
    ob.open_session(resp, "owner", s["id"], ip)
    return resp


@api(open_to_all=True)
async def api_challenge(req, b, who):
    ob, now = req.app["onboard"], time.time()
    for n in [n for n, t in ob.challenges.items() if t < now]:
        del ob.challenges[n]
    if len(ob.challenges) >= 64:
        ob.challenges.pop(next(iter(ob.challenges)))
    n = secrets.token_hex(16)
    ob.challenges[n] = now + CHALLENGE_TTL
    return {"n": n}


@api(open_to_all=True)
async def api_signin(req, b, who):
    ob, p = req.app["onboard"], req.app["pairing"]
    ip, n, sid, mac = req.remote, b.get("n"), b.get("sid"), b.get("mac")
    wait = p.key_ip.blocked(ip)
    if wait:
        raise Fail(429, "locked_out", "Too many wrong sign-ins. Try again in %d s." % wait, retry=wait)
    exp = ob.challenges.pop(n, None) if isinstance(n, str) else None
    s = p.screens.get(sid) if isinstance(sid, str) else None
    good = bool(exp and exp >= time.time() and s and isinstance(mac, str) and len(mac) == 64 and
                hmac.compare_digest(mac.lower().encode(), pairing.hmac_hex(p.key_of(s), "setup|" + n).encode()))
    if not good:
        p.key_ip.fail(ip)
        raise Fail(403, "bad_signin", "This screen couldn't sign in. Pair it again.")
    p.key_ip.ok(ip)
    if "admin" not in s["perms"]:
        raise Fail(403, "not_admin", "This screen isn't allowed to change settings (it needs admin).")
    resp = web.json_response({"ok": True, "screen": p.public(s)}, headers=access.NO_STORE)
    ob.open_session(resp, "admin", sid, ip)
    return resp


async def save_one(app, req, key, v):
    ob, st, p = app["onboard"], app["onboard"].state, app["pairing"]
    hooks = app["hooks"]
    loop = asyncio.get_running_loop()
    if key == "name":
        if not isinstance(v, str) or not v.strip() or len(v.strip()) > pairing.NAME_MAX:
            raise Fail(400, "bad_name", "Give your PC a name (1-40 characters)")
        p.set_device_name(v)
    elif key == "modules":
        if not isinstance(v, dict) or not all(k in MODULE_IDS and isinstance(x, bool) for k, x in v.items()):
            raise Fail(400, "bad_modules", "modules must map module ids to true or false")
        sup = ob.support()
        bad = [k for k, x in v.items() if x and sup[k]]
        if bad:
            raise Fail(400, "unsupported", "%s: %s" % (bad[0], sup[bad[0]]))
        was_on = {m for m in MODULE_IDS if ob.module_on(m)}
        st.modules.update(v)
        st.save()
        on = {m for m in MODULE_IDS if ob.module_on(m)}
        s = app["settings"]
        pages, home = layout(s.get("pages"), s.get("home"), on, was_on)
        changed, err = s.apply({"pages": pages, "home": home})
        if err:
            raise ValueError(err)
        # The new module state takes effect here, before any await: generations, cancelled work, started tasks.
        # A save that overlaps this one (a slow screen holds the broadcast below) can't skip an off.
        hooks["modules_sync"]()
        await hooks["settings_changed"](changed)
        await hooks["modules_changed"]()
    elif key == "weather":
        if v is None:
            loc = dict(settings.defaults(app["cfg"])["location"] or {})
            if not loc:
                raise Fail(400, "no_default", "There's no default location in config.json")
            st.weather_source, st.weather_region = "default", ""
        else:
            if not isinstance(v, dict):
                raise Fail(400, "bad_weather", "weather must be a place or null")
            device = v.get("source") == "device"
            name = DEVICE_PLACE if device else v.get("name")
            loc = {"name": name, "lat": v.get("lat"), "lon": v.get("lon")}
            region = "" if device else v.get("region") or ""
            if not isinstance(region, str) or len(region) > 120:
                raise Fail(400, "bad_weather", "region must be text")
            st.weather_source, st.weather_region = ("device" if device else "search"), region
        changed, err = app["settings"].apply({"location": loc})
        if err:
            raise Fail(400, "bad_weather", err)
        st.save()
        await hooks["settings_changed"](changed)
    elif key == "calendar_url":
        if v is None:
            p.secrets.drop("calendar_url")
        else:
            url = clean_ics(v)
            need_keychain(p)
            await check_calendar(loop, url)
            keep_secret(p, "calendar_url", url)
        await hooks["calendar_changed"]()
    elif key == "assistant":
        if not isinstance(v, dict) or v.get("provider") not in PROVIDERS:
            raise Fail(400, "bad_provider", "Pick one of: %s" % ", ".join(PROVIDERS))
        prov = v["provider"]
        if prov in KEYED:
            need_keychain(p)                               # its key can only live in the keychain
            if v.get("key"):
                k = clean_key(v["key"])
                keep_secret(p, KEYED[prov], k)
            elif not p.secrets.peek(KEYED[prov]):
                raise Fail(400, "key_missing", "Paste your API key")
        model = v.get("model") or ""
        if prov == "ollama" and model and model not in ob.ollama()["models"]:
            raise Fail(400, "bad_model", "That model isn't installed in Ollama")
        if not isinstance(model, str) or (model and not MODEL_NAME.fullmatch(model)):
            raise Fail(400, "bad_model", "model must be a model name")
        cli = ""
        if prov == "cli":
            cli = v.get("cli")
            if cli not in dict(CLIS):
                raise Fail(400, "bad_cli", "cli must be claude or codex")
            if not cli_path(app, cli):
                raise Fail(400, "cli_missing", "%s isn't installed on this PC" % dict(CLIS)[cli])
            changed, err = app["settings"].apply({"assistant": {"engine": cli}})
            if err:
                raise ValueError(err)
            await hooks["settings_changed"](changed)
        # Ollama: an installed model; OpenAI / Anthropic: a model name, or "" for providers.DEFAULT_MODELS
        st.provider, st.model, st.cli = prov, model if prov in ("ollama", "openai", "anthropic") else "", cli
        st.save()
        await hooks["assistant_changed"]()
    elif key == "macros":
        if not isinstance(v, list) or not all(i in TEMPLATE_IDS for i in v):
            raise Fail(400, "bad_macros", "macros must be template ids")
        if ob.support()["macros"]:
            raise Fail(400, "unsupported", ob.support()["macros"])
        cfg = write_actions(ob.cfg_path, app["cfg"], set(v))
        app["cfg"]["actions"] = cfg["actions"]
        if isinstance(cfg.get("assistant"), dict) and "actions" in cfg["assistant"]:
            app["cfg"].setdefault("assistant", {})["actions"] = cfg["assistant"]["actions"]
        await hooks["actions_changed"]()
    elif key == "autostart":
        if not isinstance(v, bool):
            raise Fail(400, "bad_autostart", "autostart must be true or false")
        r = await loop.run_in_executor(None, ob.autostart.set, v)
        if r.is_failed:                     # only ok / absent count as done; the reason goes to the page
            raise Fail(502, "autostart_failed", "Couldn't confirm the autostart change: %s" % r.reason)
    else:
        raise Fail(400, "unknown_key", "Unknown setting %r" % key)


def need_keychain(p):
    """The calendar link and API keys live only in the OS keychain: without one they can't be saved."""
    if p.secrets.where != "keychain":
        raise Fail(503, "no_keychain", str(pairing.NoKeychain()))


def keep_secret(p, name, value):
    need_keychain(p)
    try:
        p.secrets.put(name, value)
    except pairing.NoKeychain as e:                       # the keychain stopped working just now
        raise Fail(503, "no_keychain", str(e))


async def check_calendar(loop, url):
    """Fetch and parse the link on the PC. Only the reason goes into an error, never the link."""
    try:
        view = await asyncio.wait_for(loop.run_in_executor(None, feeds.fetch_calendar, url, 30), 20)
    except Exception:                                     # no class name or text: it would tell what the link reached
        raise Fail(400, "not_ics", "Couldn't read that calendar. Check that it's the private iCal address.")
    return len(view.get("events") or [])


@api()
async def api_save(req, b, who):
    if len(b) != 1:
        raise Fail(400, "one_key", "Send one setting per request")
    (key, v), = b.items()
    if key == "macros" and who != ("local", None):       # the buttons list is this PC's window's to change
        raise Fail(403, "local_only", "Buttons can only be changed in the Statspad window on this PC.")
    await save_one(req.app, req, key, v)
    return await state_body(req.app, req, who)


@api()
async def api_calendar_validate(req, b, who):
    url = clean_ics(b.get("url"))
    n = await check_calendar(asyncio.get_running_loop(), url)
    return {"ok": True, "events": n}


@api()
async def api_weather_search(req, b, who):
    q = (req.query.get("q") or "").strip()
    if not 2 <= len(q) <= 60:
        raise Fail(400, "bad_query", "Type 2 to 60 letters")
    try:
        res = await asyncio.get_running_loop().run_in_executor(None, feeds.geocode, q)
    except Exception:
        raise Fail(502, "search_failed", "City search isn't reachable right now.")
    return [{"id": i, "name": r["name"], "region": r["place"], "lat": r["lat"], "lon": r["lon"]}
            for i, r in enumerate(res)]


@api()
async def api_pair_start(req, b, who):
    """{"view", "fresh"}: the offer this pairing view shows (pairing.new_code). fresh false (the view opens, or its
    offer ran out): the one live now, if any, so setup, the app and the CLI never cancel each other's QR; "New link"
    sends fresh true."""
    app, p = req.app, req.app["pairing"]
    # an offer made from a screen (an admin's setup session) sent its token over the network: approve-only
    c = p.new_code(approve=who[0] != "local", fresh=b.get("fresh") is not False, view=b.get("view"))
    link = access.pair_link(app, req, c["token"])                   # the token stays in the fragment
    base = lan_url(app, req)
    # to type in: /p, which never redirects to /setup (during setup "/" does), and opens the pairing sheet
    return dict(qr_body(link), code=c["code"], url=link, address=base.rstrip("/") + "/p", short=base[7:].rstrip("/") + "/p",
                expires_in=c["expires_in"], ask_first=p.ask_first, approve=c["approve"], offer=c["offer"],
                first=access.first_owner(app))              # the first-run owner always needs the Approve click


def qr_body(url):
    """The pairing QR as a scalable SVG: a viewBox of whole modules with the standard 4-module quiet zone on every
    side, and no fixed size, so the page can draw it at a whole number of device pixels per module (crisp, and the
    margins equal on all four sides). qr_modules is the side in modules, quiet zone included."""
    import segno
    q = segno.make(url, error="m")
    if q.version > 7:                   # a long link (2 IPs, a long host name): L keeps the modules big enough to scan
        q = segno.make(url, error="l")
    svg = q.svg_inline(omitsize=True, border=4, dark="#000", light="#fff")
    svg = svg.replace("<svg ", '<svg shape-rendering="crispEdges" preserveAspectRatio="xMidYMid meet" ', 1)
    # the same modules as rows of "0"/"1", quiet zone included: the pages draw these on a canvas at exactly N device
    # pixels per module, which no browser rounding can shift (an SVG at 125/150 % scaling can land a pixel off)
    rows = ["".join("1" if v else "0" for v in row) for row in q.matrix_iter(scale=1, border=4)]
    return {"qr_svg": svg, "qr_rows": rows, "qr_modules": len(rows)}


@api()
async def api_pair_pending(req, b, who):
    """?view=&offer=: this pairing view and the offer it shows (kept alive while it asks). "offer" in the answer is
    that offer if this view still holds it, else null: the view then (re)joins with pair/start {fresh: false}. Only
    pair/start joins a view, so a late poll from a view that left can't keep the offer alive. "perms" on a
    request: what Approve grants (`statspad pair` with permissions), else null (the defaults)."""
    now, p = int(time.time()), req.app["pairing"]
    held = p.keep(req.query.get("view"), req.query.get("offer"))
    return {"pending": [{"id": q["id"], "name": q["name"], "ip": q["ip"], "check": q["check"], "ts": now - q["age"],
                         "perms": q["perms"]} for q in p.pending()],
            "joined": p.recent(), "ask_first": p.ask_first, "offer": held, "live": p.link is not None,
            "approve": bool(p.link and p.link["approve"])}


@api()
async def api_pair_stop(req, b, who):
    """{"view"}: this pairing view closed (left the step or page, or was hidden); the offer ends with the last one."""
    req.app["pairing"].leave(b.get("view"))
    return {"ok": True}


@api()
async def api_pair_dismiss(req, b, who):
    """{"id"}: hide "<name> paired by link"; {"id", "undo": true}: unpair that screen again (Undo)."""
    p, sid = req.app["pairing"], str(b.get("id", ""))
    if b.get("undo") is True:
        if sid not in [j["id"] for j in p.recent()]:
            raise Fail(404, "not_found", "That screen isn't waiting for a decision any more.")
        if who[1] == sid:
            raise Fail(400, "own_screen", "You can't undo the screen you're using.")
        p.revoke(sid)
        print("pairing: undid the link pairing of %s (setup page)" % sid)
    p.dismiss(sid)
    return {"ok": True, "joined": p.recent()}


@api()
async def api_pair_ask(req, b, who):
    """{"on": bool}: "Ask me before a new device joins" (off: a link from this PC pairs a screen in one tap)."""
    if not isinstance(b.get("on"), bool):
        raise Fail(400, "bad_input", "on must be true or false")
    req.app["pairing"].set_ask_first(b["on"])
    return {"ok": True, "ask_first": req.app["pairing"].ask_first}


@api()
async def api_pair_approve(req, b, who):
    app, ob = req.app, req.app["onboard"]
    perms = b.get("perms")
    first = ob.state.owner is None and not ob.state.done
    if perms is None and first:
        perms = list(pairing.PERMS)
    # else None: the permissions the request's offer asked for (`statspad pair view remote`), or the defaults
    s = app["pairing"].decide(str(b.get("id", "")), True, perms)
    if first:
        ob.state.owner = s["id"]
        ob.state.save()
    print("pairing: approved \"%s\" (%s) with %s (setup page)" % (s["name"], s["id"], ", ".join(s["perms"])))
    return {"ok": True, "screen": s}


@api()
async def api_pair_decline(req, b, who):
    req.app["pairing"].decide(str(b.get("id", "")), False)
    return {"ok": True}


# ---------- the macro editor's backend (the editor window itself is built later) ----------
# Every route here answers only this PC's own Statspad window, after setup: an admin screen's cookie gets 403.
MAX_MACROS = 100


def editor_only(app, who):
    if who != ("local", None) or not app["onboard"].state.done:
        raise Fail(403, "local_only", "Macros can only be edited in the Statspad window on this PC.")


def raw_actions(app):
    return [a for a in app["cfg"].get("actions", []) if isinstance(a, dict)]


def legacy_table(a):
    """An older entry as the editor's read-only table: its type, its path and its arguments, as text."""
    args = a.get("args")
    return {"type": str(a.get("type", ""))[:20], "path": str(a.get("path", ""))[:300],
            "args": " ".join(str(x) for x in args)[:300] if isinstance(args, list) else ""}


def macro_view(app, a):
    try:
        plat = macros.entry_platform(a)
    except ValueError:
        plat = "win"
    legacy = macros.is_legacy(a)
    steps = macros.legacy_steps(a) if legacy else a.get("steps")
    return {"id": a.get("id"), "label": a.get("label", a.get("id")), "group": a.get("group", "Actions"),
            "icon": a.get("icon"), "platform": plat, "legacy": legacy, "steps": steps,
            "readonly": legacy and a.get("type") not in ("hotkey", "media", "volume", "lock"),   # a program's path and arguments
            "raw": legacy_table(a) if legacy else None,
            "risky": macros.risky(a), "here": macros.runs_here(a) if plat in macros.PLATFORMS else False,
            "assistant": a.get("id") in app["assistant"].allowed}


def clean_macro(item, ops):
    """One macro from the editor: fields checked, steps cleaned. Only the step format (legacy entries never come here)."""
    if not isinstance(item, dict):
        raise ValueError("a macro must be an object")
    mid, label = item.get("id"), item.get("label")
    if not isinstance(mid, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", mid):
        raise ValueError("id must be 1-40 chars of A-Z a-z 0-9 _ . -")
    if not isinstance(label, str) or not label.strip() or len(label) > 40:
        raise ValueError("a macro needs a name of up to 40 characters")
    group = item.get("group", "Actions")
    if not isinstance(group, str) or not group.strip() or len(group) > 30:
        raise ValueError("group must be up to 30 characters")
    plat = item.get("platform", macros.here() if macros.here() in macros.PLATFORMS else "any")
    if plat not in macros.PLATFORMS:
        raise ValueError("platform must be win, mac or any")
    out = {"id": mid, "label": label.strip(), "group": group.strip()}
    if item.get("icon") in ops.ICONS:
        out["icon"] = item["icon"]
    out["platform"] = plat
    out["steps"] = macros.clean_steps(item.get("steps"), ops)
    return out


@api()
async def api_macros(req, b, who):
    app = req.app
    editor_only(app, who)
    host = macros.here()
    names = sorted(platform.features().apps()) if host in ("win", "mac") else []
    return {"host": host, "platforms": list(macros.PLATFORMS),
            "macros": [macro_view(app, a) for a in raw_actions(app)],
            "apps": [{"id": n, "name": n} for n in names],
            "defaults": [{"id": t["id"], "label": t["label"], "group": t["group"], "icon": t.get("icon"),
                          "platform": macros.entry_platform(t), "steps": macros.legacy_steps(t)} for t in TEMPLATES],
            "limits": {"steps": macros.MAX_STEPS, "text": macros.MAX_TEXT, "wait_ms": macros.MAX_WAIT_MS,
                       "wait_total_ms": macros.MAX_WAIT_TOTAL_MS, "step_types": list(macros.STEP_TYPES)},
            "accessibility": accessibility()}


def backup_macros(cfg_path):
    """config.json.bak-macros: a copy of the file as it was before the editor's first save (an existing backup stays),
    created owner-only and in the same folder, so it has the same protection as config.json."""
    src = Path(cfg_path)
    dst = src.with_name(src.name + ".bak-macros")
    if dst.exists() or not src.exists():
        return
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(src.read_bytes())


def action_spans(text):
    """Where each entry of the top-level "actions" array starts and ends in the file's text, as (start, end) pairs, or
    None when the text isn't laid out the way json.loads read it."""
    dec = json.JSONDecoder()

    def ws(i):
        while i < len(text) and text[i] in " \t\r\n":
            i += 1
        return i

    try:
        i = ws(0)
        if text[i] != "{":
            return None
        i = ws(i + 1)
        while text[i] != "}":
            key, i = dec.raw_decode(text, i)
            i = ws(i)
            if text[i] != ":":
                return None
            i = ws(i + 1)
            if key == "actions" and text[i] == "[":
                spans, i = [], ws(i + 1)
                while text[i] != "]":
                    j = i
                    _, i = dec.raw_decode(text, i)
                    spans.append((j, i))
                    i = ws(i)
                    if text[i] == ",":
                        i = ws(i + 1)
                return spans
            _, i = dec.raw_decode(text, i)
            i = ws(i)
            if text[i] == ",":
                i = ws(i + 1)
    except (ValueError, IndexError):
        return None
    return None


def set_platform_text(raw, value):
    """The entry's source text with its "platform" value replaced, everything else exactly as it was. The key may be
    written with escapes ("platfor\u006d"), which is why the entry is read by its parts, not searched. None when the
    entry isn't laid out that way."""
    dec = json.JSONDecoder()

    def ws(i):
        while i < len(raw) and raw[i] in " \t\r\n":
            i += 1
        return i

    try:
        i = ws(0)
        if raw[i] != "{":
            return None
        i = ws(i + 1)
        while raw[i] != "}":
            key, i = dec.raw_decode(raw, i)
            i = ws(i)
            if raw[i] != ":":
                return None
            i = ws(i + 1)
            start = i
            _, i = dec.raw_decode(raw, i)
            if key == "platform":
                return raw[:start] + json.dumps(value) + raw[i:]
            i = ws(i)
            if raw[i] == ",":
                i = ws(i + 1)
    except (ValueError, IndexError):
        return None
    return None


def entry_platform_or_none(a):
    try:
        return macros.entry_platform(a)
    except ValueError:
        return None


@api()
async def api_macros_save(req, b, who):
    from . import server
    app = req.app
    ob = app["onboard"]
    editor_only(app, who)
    items = b.get("macros")
    if not isinstance(items, list) or len(items) > MAX_MACROS or len(b) != 1:
        raise Fail(400, "bad_macros", "Send {\"macros\": [...]} with up to %d macros" % MAX_MACROS)
    try:
        text = Path(ob.cfg_path).read_bytes().decode("utf-8")       # bytes: no newline translation, ever
        cfg = json.loads(text)
    except (OSError, ValueError):
        text, cfg = None, json.loads(json.dumps(app["cfg"]))
    # the old entries as the file holds them (their own key order and values) with their own source text; an id can
    # repeat for another platform
    spans = action_spans(text) if text is not None else None
    acts = cfg.get("actions", [])
    if spans is not None and len(spans) != len(acts):
        spans = None
    old = [(a, text[spans[k][0]:spans[k][1]] if spans else None) for k, a in enumerate(acts)
           if isinstance(a, dict) and macros.is_legacy(a)]
    out, ticked, raws = [], [], []
    for item in items:
        raws.append(None)
        if isinstance(item, dict) and item.get("legacy") is True:       # read-only: the original entry, as it was
            plat = item.get("platform")
            a, raw = next(((x, r) for x, r in old if x.get("id") == item.get("id")
                           and (plat is None or entry_platform_or_none(x) == plat)
                           and not any(x is y for y in out)), (None, None))
            if a is None:
                raise Fail(400, "bad_macros", "Unknown existing button %r" % str(item.get("id"))[:40])
            eff = entry_platform_or_none(a)
            if eff is not None and "platform" in a and eff != a["platform"]:
                # an "any" entry for one OS's own keys: now the owner has saved, it is written as that OS's entry
                a = dict(a, platform=eff)
                if raw is not None:
                    raw = set_platform_text(raw, eff)
                    if raw is None or json.loads(raw) != a:
                        raw = None                              # laid out in a way we can't edit in place: re-written
            raws[-1] = raw
            out.append(a)
        else:
            try:
                a = clean_macro(item, server._Ops)
                server.compile_action(a)
            except (ValueError, KeyError) as e:
                raise Fail(400, "bad_macro", "%s: %s" % (str(item.get("id"))[:40] if isinstance(item, dict) else "?", e))
            out.append(a)
        if isinstance(item, dict) and item.get("assistant") is True:
            ticked.append(out[-1]["id"])
    seen = {}
    for a in out:
        p = macros.entry_platform(a)
        if any(q == "any" or p == "any" or q == p for q in seen.get(a["id"], ())):
            raise Fail(400, "duplicate", "Two macros share the id %r" % a["id"])
        seen.setdefault(a["id"], []).append(p)
    backup_macros(ob.cfg_path)
    cfg["actions"] = out
    asst = cfg.setdefault("assistant", {}) if not isinstance(cfg.get("assistant"), dict) else cfg["assistant"]
    asst["actions"] = [i for i in dict.fromkeys(ticked)]          # only what the owner ticked; new macros start off
    p = Path(ob.cfg_path)
    # an old entry the owner didn't edit goes back with its source text exactly as the file had it (spacing, escapes)
    doc = dict(cfg, actions=[a if raws[k] is None else chr(0) + "kept%d" % k + chr(0) for k, a in enumerate(out)])
    body = json.dumps(doc, indent=2, ensure_ascii=False)
    crlf = text is not None and text.count("\r\n") * 2 > text.count("\n")      # the file's own line endings
    if crlf:
        body = body.replace("\n", "\r\n")
    for k, raw in enumerate(raws):
        if raw is not None:
            mark = json.dumps(chr(0) + "kept%d" % k + chr(0), ensure_ascii=False)
            if body.count(mark) != 1:
                body = json.dumps(dict(cfg, actions=out), indent=2, ensure_ascii=False)       # never happens; safe layout
                break
            body = body.replace(mark, raw)
    paths.write_atomic(p, body.encode("utf-8"))
    app["cfg"]["actions"] = cfg["actions"]
    app["cfg"].setdefault("assistant", {})["actions"] = asst["actions"]
    app["assistant"].allowed = list(asst["actions"])
    await app["hooks"]["actions_changed"]()
    return {"macros": [macro_view(app, a) for a in raw_actions(app)]}


@api()
async def api_macros_test(req, b, who):
    """Run one macro once on this PC (the editor's Test button). A macro as written in the editor, or an existing id."""
    from . import server
    app = req.app
    editor_only(app, who)
    if len(b) != 1:
        raise Fail(400, "bad_macro", "Send one macro")
    if "id" in b:
        a = app["actions"].get(b["id"]) if isinstance(b["id"], str) else None
        if a is None:
            raise Fail(404, "not_found", "No such button on this PC")
    else:
        try:
            m = b.get("macro")
            a = server.compile_action(clean_macro(m, server._Ops))
        except (ValueError, KeyError) as e:
            raise Fail(400, "bad_macro", str(e))
    if not macros.runs_here(a):
        raise Fail(400, "other_os", "That macro is for another OS")
    if app.get("demo"):
        print("demo: macro test (nothing runs in the demo)")
        return {"ok": True}
    try:
        done, why = await asyncio.get_running_loop().run_in_executor(None, macros.GATE.run, "editor", a["run"])
    except Exception as e:
        # the text of a step never goes in the log or the answer: only the kind of failure and which step
        print("macro test failed: %s: %s" % (type(e).__name__, str(e)[:120]))
        r = macros.reason_of(e)
        why = "needs_accessibility" if r == macros.REASON_ACCESS else (r or ("app_missing" if isinstance(e, KeyError) else "failed"))
        raise Fail(500, "run_failed", "It didn't run.", step=getattr(e, "step", None), reason=why)
    if not done:
        raise Fail(429, "busy", why)
    return {"ok": True}


def accessibility():
    """{"mac", "ok", "titles"}: whether this Mac lets Statspad press keys (ok) and read window titles (titles, the
    optional Screen Recording switch; checked, never asked for). Polled by the guide only while it is open."""
    if sys.platform != "darwin":
        return {"mac": False, "ok": None, "titles": None}
    from .platform import macos
    return {"mac": True, "ok": bool(macos.accessibility_ok()), "titles": bool(macos.screen_recording_ok()),
            "packaged": bool(getattr(sys, "frozen", False))}


def pc_only(who):
    """The guide's routes: this PC's own window, also during setup (they read one yes/no and open a fixed pane)."""
    if who != ("local", None):
        raise Fail(403, "local_only", "This can only be done in the Statspad window on this PC.")


@api()
async def api_accessibility(req, b, who):
    pc_only(who)
    return accessibility()


@api()
async def api_accessibility_open(req, b, who):
    """POST {"pane": "accessibility" | "screen"}: opens one of two fixed System Settings panes (default accessibility)."""
    pc_only(who)
    if sys.platform != "darwin":
        raise Fail(400, "not_mac", "Accessibility permission is only needed on a Mac")
    pane = b.get("pane", "accessibility")
    if pane not in ("accessibility", "screen"):
        raise Fail(400, "bad_pane", "Unknown pane")
    f = platform.features()
    (f.open_screen_recording_settings if pane == "screen" else f.open_accessibility_settings)()
    return {"ok": True}


@api()
async def api_screen_perms(req, b, who):
    sid, perms = str(b.get("id", "")), b.get("perms")
    if who[1] == sid and isinstance(perms, list) and "admin" not in perms:
        raise Fail(400, "own_admin", "You can't take admin away from the screen you're using.")
    req.app["pairing"].set_perms(sid, perms)
    return await state_body(req.app, req, who)


@api()
async def api_update(req, b, who):
    """POST /setup/api/update {"op": "check" | "install"} or {"op": "auto", "auto": true | false}: Check now, Restart
    into the ready update, and the tray app's automatic-check switch, from setup and the app's Settings (both send
    the CSRF header). Who may: api() (the setup code before setup is done; then this PC's local session or a
    screen's session, which only a screen with admin gets: 401 without one). Each is relayed to the tray app
    (statspad/updates.py); an install is confirmed with the release feed and verified before anything runs. While
    the Updates module is off the server relays nothing (its work would be dropped)."""
    from . import updates
    app, op = req.app, b.get("op")
    if op not in ("check", "install", "auto"):
        raise Fail(400, "bad_op", "op must be check, install or auto")
    if op == "auto" and not isinstance(b.get("auto"), bool):
        raise Fail(400, "bad_auto", "auto must be true or false")
    if not app["onboard"].module_on("updates"):
        raise Fail(409, "updates_off", "Turn on Updates first")
    if app.get("demo"):
        raise Fail(400, "demo", "The demo doesn't update")
    if not updates.installed():
        raise Fail(409, "from_source", updates.FROM_SOURCE)
    if op == "auto":
        err = await modules.spawn(app, "updates", updates.run_set_auto(app, b["auto"]))
        if err:
            raise Fail(502, "not_saved", err)
    elif op == "check":
        await modules.spawn(app, "updates", updates.run_check(app))
        if app["updates"].error:
            raise Fail(502, "check_failed", app["updates"].error)
    else:
        if app["updates"].busy:
            raise Fail(409, "busy", "Statspad is already %s." % app["updates"].busy)
        # The download can take minutes: start it and answer now; the page follows "busy" and "error" in the state.
        modules.spawn(app, "updates", updates.start_install(app))
        await asyncio.sleep(0)
    return await state_body(app, req, who)


@api()
async def api_finish(req, b, who):
    app, ob = req.app, req.app["onboard"]
    if "autostart" in b:
        await save_one(app, req, "autostart", b["autostart"])
    ob.finish()
    print("setup: done")
    out = {"ok": True, "dashboard_url": lan_url(app, req)}
    if who[0] == "local":
        # This PC: on to its own app page, never the screens' dashboard (that asks this browser for a pairing code).
        # A one-time link like `statspad setup`'s carries the local session over (loopback is no longer enough).
        out["app_url"] = "/app/open?t=%s" % ob.new_link("app")
        if b.get("browser") is True:                      # "Open in browser instead", from the tray's window too
            from .app_window import open_in_browser
            out["browser"] = await open_in_browser(req)
    return out


async def setup_open(req):
    """GET /setup/open?t=<one-time token>: this PC's browser trades the link `statspad setup` opened for a local
    session, then lands on /setup#s=<session token>. Loopback only; each token works once, for LINK_TTL s."""
    ob = req.app["onboard"]
    loop = access.is_loopback(req.remote) and access.is_loopback_host(req.host)
    if not loop or not ob.use_link(req.query.get("t")):
        return web.Response(status=403, text="This setup link has expired or was already used. Run `statspad setup` "
                            "on this PC again.", headers=access.NO_STORE)
    # n=running: a second launch found Statspad already running; the page says so (#running is all it reads).
    # n=pair: the tray's "Show pairing QR" lands on the pairing step.
    # The session token rides in the fragment (no request or log carries it); the page moves it to sessionStorage.
    tok = ob.open_session(None, "local", None, req.remote)
    n = req.query.get("n")
    to = "/setup#s=%s%s" % (tok, "&go=" + n if n in ("running", "pair") else "")
    return web.HTTPFound(to, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@access.admin
async def pc_setup_link(req, b):
    """For `statspad setup` and `statspad open` (loopback + the admin key): a one-time link that opens the setup
    page on this PC. {"note": "running"}: the page says Statspad was already running; {"note": "pair"}: it opens
    at the pairing step."""
    ob = req.app["onboard"]
    b = b if isinstance(b, dict) else {}
    where = "app" if b.get("page") == "app" else "setup"      # {"page": "app"}: the app page (/app/open)
    tok = ob.new_link(where)
    note = b.get("note")
    note = "&n=" + note if note in ("running", "pair") else ""
    out = {"url": "http://127.0.0.1:%d/%s/open?t=%s%s" % (access.port_of(req), where, tok, note),
           "expires_in": LINK_TTL}
    if not ob.state.done:                                  # before setup is done: a fresh code for the tablet too
        out["setup_code"] = ob.new_code()
    return out


async def code_ticker(app):
    """aiohttp cleanup context: drops an expired setup code on time (never makes a new one by itself). Only until
    setup is done: after that there are no setup codes, and the server runs no loop that isn't a module's."""
    async def tick():
        while not app["onboard"].state.done:
            await asyncio.sleep(5)
            app["onboard"].current_code()
    task = asyncio.ensure_future(tick())
    yield
    task.cancel()


def setup(app, data_dir, cfg_path):
    app["onboard"] = Onboard(app, data_dir, cfg_path)
    app["onboard"].start()
    app.cleanup_ctx.append(code_ticker)
    r = app.router
    r.add_get("/setup", setup_page)
    r.add_get("/setup/open", setup_open)
    r.add_post("/pc/api/setup/link", pc_setup_link)
    r.add_get("/setup/api/state", api_state)
    r.add_post("/setup/api/unlock", api_unlock)
    r.add_post("/setup/api/code", api_new_code)
    r.add_get("/setup/api/challenge", api_challenge)
    r.add_post("/setup/api/signin", api_signin)
    r.add_post("/setup/api/save", api_save)
    r.add_post("/setup/api/calendar/validate", api_calendar_validate)
    r.add_get("/setup/api/weather/search", api_weather_search)
    r.add_post("/setup/api/pair/start", api_pair_start)
    r.add_get("/setup/api/pair/pending", api_pair_pending)
    r.add_post("/setup/api/pair/approve", api_pair_approve)
    r.add_post("/setup/api/pair/decline", api_pair_decline)
    r.add_post("/setup/api/pair/dismiss", api_pair_dismiss)
    r.add_post("/setup/api/pair/ask", api_pair_ask)
    r.add_post("/setup/api/pair/stop", api_pair_stop)
    r.add_post("/setup/api/screens/perms", api_screen_perms)
    r.add_get("/setup/api/macros", api_macros)
    r.add_post("/setup/api/macros", api_macros_save)
    r.add_post("/setup/api/macros/test", api_macros_test)
    r.add_get("/setup/api/accessibility", api_accessibility)
    r.add_post("/setup/api/accessibility/open", api_accessibility_open)
    r.add_post("/setup/api/finish", api_finish)
    r.add_post("/setup/api/update", api_update)


def done(app):
    return app["onboard"].state.done


def may_open_browser(clicked=False):
    """Only for a person at a terminal: never in tests, agents, CI, the background supervisor or with --no-browser.
    `clicked`: `statspad open`, which a person starts from the Start menu or the installer's last page, with no
    terminal; the same STATSPAD_NO_BROWSER and CI rules apply."""
    if os.environ.get("STATSPAD_NO_BROWSER") or os.environ.get("CI"):
        return False
    if clicked:
        return True
    try:
        return bool(sys.stdin and sys.stdin.isatty() and sys.stdout and sys.stdout.isatty())
    except (ValueError, OSError):
        return False
