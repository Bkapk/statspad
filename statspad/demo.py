# SPDX-License-Identifier: AGPL-3.0-or-later
"""`statspad demo`: Statspad with made-up data, for a first look, screenshots and docs.

- Every module shows fake data: stats, now playing, volume, weather, calendar, to-dos, markets, Statsy (canned
  answers), Claude/Codex usage, batteries, windows, clipboard, Remote, uptime.
- Nothing real: no network (any name other than this PC's loopback fails to resolve), no PC data (name, addresses,
  boot time, microphones, installed CLIs and Ollama are all stand-ins), no keychain, and no button or media key
  reaches the PC. Data lives in a temporary folder that is deleted when the demo stops.
- No pairing on this PC: the demo serves on 127.0.0.1 only, and a browser on this PC is handed a demo screen's key.
- `statspad demo --setup` starts at the first-run setup instead (the setup page on this PC needs no code).
- `statspad demo --app` opens the PC's app page (/app) with made-up devices and health; http://127.0.0.1:8780/app
  works in any demo.
"""
import asyncio
import contextlib
import json
import math
import os
import shutil
import socket
import tempfile
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlencode

DEMO_PORT = 8780                 # not 8790: a real Statspad on this PC keeps its port
DEMO_IP = "192.168.1.50"         # a made-up LAN address, shown wherever the real one would be
DEMO_NAME = "Demo-PC"
DEMO_HOST = "statspad-demo-pc"   # the .local name the setup page shows
SCREEN = "Demo screen"
OTHER_SCREEN = "Kitchen iPad"     # a second made-up screen, for the app page's Devices


# ---------- nothing leaves the PC ----------
class NoNetwork(socket.gaierror):
    pass


def _loopback_only(real):
    def getaddrinfo(host, *a, **k):
        h = host.decode() if isinstance(host, bytes) else host
        if h not in (None, "localhost", "127.0.0.1", "::1"):
            raise NoNetwork(socket.EAI_NONAME, "demo mode: no network (%s)" % str(h)[:60])
        return real(host, *a, **k)
    return getaddrinfo


# ---------- made-up data ----------
TRACKS = [("Midnight Drive", "Demo Artist", "Night Roads", 241), ("Paper Planes", "The Placeholders", "Example EP", 198),
          ("Quiet Harbour", "Sample Ensemble", "Test Pressing", 305)]
TODOS = [("Water the plants", False), ("Call the bank", False), ("Book train tickets", True)]
MARKETS = [{"symbol": "NVDA", "label": "NVIDIA"}, {"symbol": "TTWO", "label": "Take-Two"},
           {"symbol": "VOO", "label": "S&P 500 ETF"}, {"symbol": "EUR=X", "label": "USD/EUR"}]
BASE = {"NVDA": (142.0, "USD"), "TTWO": (186.0, "USD"), "VOO": (521.0, "USD"), "EUR=X": (0.93, "EUR")}
PLACES = [{"name": "Demo City", "place": "Demo City, Example Region, Nowhere", "lat": 50.0, "lon": 10.0},
          {"name": "Sample Town", "place": "Sample Town, Example Region, Nowhere", "lat": 51.0, "lon": 11.0}]
# Statsy's earlier chat. The answer uses only this demo's own value ranges (stats(): 16 threads, 4.2 GHz, CPU about
# 8-22 %, GPU 48-56 °C); the launch screenshots show this exchange.
HISTORY = [("How busy is my CPU right now?",
            "Not very. All 16 threads are mostly idle, at around 15% and 4.2 GHz. "
            "The GPU is cool too, at about 50 °C.")]
ANSWER = ("This is the demo, so I'm canned text, not a real model. On your PC I answer from the live dashboard "
          "(stats, weather, calendar, to-dos) and press only the buttons you allow.")


def _wave(t, period, lo, hi, phase=0.0):
    return lo + (hi - lo) * (0.5 + 0.5 * math.sin(2 * math.pi * t / period + phase))


def stats(now=None):
    now = now or time.time()
    cores = [round(_wave(now, 9 + i % 5, 2, 18 + i % 4 * 6, i)) for i in range(16)]
    return {"type": "stats", "ts": now, "cpu": round(sum(cores) / len(cores), 1), "cores": cores, "freq": 4200,
            "ram": {"used": int(_wave(now, 120, 13.6e9, 14.4e9)), "total": 32000000000},
            "net": {"up": _wave(now, 17, 40e3, 80e3), "down": _wave(now, 23, 0.6e6, 1.2e6)},
            "io": {"read": _wave(now, 29, 0.12e6, 0.28e6), "write": _wave(now, 31, 0.4e6, 0.6e6)},
            "disks": [{"name": "C:", "used": 412000000000, "total": 1000000000000},
                      {"name": "D:", "used": 1310000000000, "total": 2000000000000}],
            "uptime": int(now - boot_time(now)),
            "gpu": {"name": "Demo GPU", "load": round(_wave(now, 13, 12, 34)), "temp": round(_wave(now, 60, 48, 56)),
                    "vram_used_mb": 3100, "vram_total_mb": 12288, "source": "demo"}}


def boot_time(now=None):
    return int((now or time.time()) - 2.6 * 86400)


def weather(now=None):
    now = now or time.time()
    day0 = int(now // 86400 * 86400)
    codes = [2, 3, 61, 1, 0, 71, 3]
    days = [{"t": day0 + i * 86400, "code": c, "icon": _icon(c), "hi": 7 - i % 3, "lo": 1 - i % 2,
             "rain": [10, 20, 70, 5, 0, 55, 30][i], "rise": day0 + i * 86400 + 7 * 3600 + 1800,
             "set": day0 + i * 86400 + 16 * 3600 + 600, "uv": 1.5, "wind": 9 + i} for i, c in enumerate(codes)]
    hours = [{"t": int(now // 3600 * 3600) + h * 3600, "temp": round(4 + 3 * math.sin(h / 4.0), 1),
              "icon": _icon(2 if h % 5 else 3), "rain": 10 + h % 4 * 5} for h in range(12)]
    return {"type": "weather", "name": "Demo City", "temp": 4.5, "feels": 2.1, "code": 2, "text": "Partly cloudy",
            "icon": "cloud_sun", "is_day": True, "wind": 11.0, "humidity": 72, "utc_offset": 0, "days": days,
            "hours": hours, "sun": [{"rise": d["rise"], "set": d["set"]} for d in days[:3]], "updated": now}


def _icon(code):
    from . import feeds
    return feeds.weather_icon(code)


def calendar(now=None):
    now = now or time.time()
    lt = time.localtime(now)
    today = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))

    def ev(day, h, m, mins, title, where=""):
        s = int(today + day * 86400 + h * 3600 + m * 60)
        return {"title": title, "start": s, "end": s + mins * 60, "all_day": False, "where": where, "notes": ""}
    events = [ev(0, 9, 30, 15, "Team stand-up", "Video call"), ev(0, 14, 0, 60, "Design review", "Room 2"),
              ev(0, 18, 30, 90, "Climbing"), ev(1, 11, 0, 45, "Dentist", "Example Street 1"),
              {"title": "Release day", "start": int(today + 2 * 86400), "end": int(today + 3 * 86400),
               "all_day": True, "where": "", "notes": ""}]
    upcoming = [e for e in events if e["end"] > now]
    return {"type": "calendar", "set": True, "events": upcoming, "next": next(
        (e for e in upcoming if e["start"] >= now), None), "days": 7, "updated": now}


def usage(now=None):
    now = now or time.time()
    return {"claude": {"session": {"pct": 42.0, "resets": now + 2 * 3600 + 600},
                       "week": {"pct": 61.0, "resets": now + 3 * 86400}, "updated": now},
            "plan": "Pro", "claude_note": None,
            "codex": {"session": {"pct": 18.0, "resets": now + 3 * 3600, "reset": False, "window_min": 300},
                      "week": {"pct": 35.0, "resets": now + 5 * 86400, "reset": False, "window_min": 10080},
                      "updated": now, "plan": "plus"}}


class Markets:
    """A markets provider (feeds.MarketsProvider) with made-up prices: no network."""
    name = "demo"

    def _series(self, sym, n, step, now):
        base, _cur = BASE.get(sym, (100.0, "USD"))
        seed = sum(map(ord, sym))
        return [[int(now - (n - 1 - i) * step), round(base * (1 + 0.03 * math.sin((i + seed) / 7.0)
                                                              + 0.01 * math.sin((i * 3 + seed) / 2.0)), 4)]
                for i in range(n)]

    def quotes(self, symbols):
        now, out = time.time(), []
        for s in symbols:
            sym = s.get("symbol")
            pts = [p for _t, p in self._series(sym, 49, 300, now)]
            prev = pts[0] * 1.01
            out.append({"symbol": sym, "label": s.get("label") or sym, "price": pts[-1], "prev": prev,
                        "change": pts[-1] - prev, "pct": (pts[-1] - prev) / prev * 100,
                        "currency": BASE.get(sym, (0, "USD"))[1], "spark": pts, "open": True, "time": int(now)})
        return out

    def chart(self, sym, rng):
        steps = {"1D": (78, 300), "5D": (65, 1800), "1M": (22, 86400), "6M": (126, 86400), "1Y": (52, 7 * 86400)}
        n, step = steps.get(rng, (78, 300))
        pts = self._series(sym, n, step, time.time())
        vals = [p for _t, p in pts]
        return {"symbol": sym, "points": pts, "hi": max(vals), "lo": min(vals), "first": vals[0], "last": vals[-1],
                "currency": BASE.get(sym, (0, "USD"))[1], "price": vals[-1], "day_hi": max(vals[-12:]),
                "day_lo": min(vals[-12:]), "year_hi": max(vals) * 1.2, "year_lo": min(vals) * 0.8, "range": rng}


class Media:
    """A media backend (platform media_backend's interface) that plays made-up tracks; nothing reaches the PC."""
    available = True

    def __init__(self, clock=time.time):
        self.clock, self.i, self.playing, self.pos, self.at = clock, 0, True, 95.0, clock()

    def _pos(self):
        dur = TRACKS[self.i][3]
        p = self.pos + (self.clock() - self.at if self.playing else 0)
        return min(p, dur)

    async def read(self):
        title, artist, album, dur = TRACKS[self.i]
        return {"type": "media", "app": "Spotify", "title": title, "artist": artist, "album": album,
                "status": "playing" if self.playing else "paused", "pos": round(self._pos(), 1), "dur": dur,
                "can_seek": True, "can_next": True, "can_prev": True, "art": None,
                "art_color": {"dark": "#7d6bd6", "light": "#5f4fc0"}, "at": self.clock()}

    async def command(self, op, pos=None):
        p = self._pos()
        if op in ("play_pause", "play", "pause"):
            self.playing = (not self.playing) if op == "play_pause" else op == "play"
        elif op in ("next", "prev"):
            self.i = (self.i + (1 if op == "next" else -1)) % len(TRACKS)
            p = 0.0
        elif op == "seek" and isinstance(pos, (int, float)):
            p = max(0.0, min(float(pos), TRACKS[self.i][3]))
        else:
            return False
        self.pos, self.at = p, self.clock()
        return True


def answers():
    """Statsy's provider in the demo: canned text, streamed like a model, no network."""
    from . import providers

    class Demo(providers.Ollama):
        name = "Demo answers"

        def problem(self, model, key):
            return None

        async def reply(self, call, system, prompt, model, key, on_delta, timeout):
            out = ""
            for word in ANSWER.split(" "):
                out += (" " if out else "") + word
                await on_delta(out)
                await asyncio.sleep(0.03)
            return out
    return Demo()


# ---------- the demo tasks (they stand in for the modules' real ones) ----------
def _publish(app, msg):
    from .server import publish
    return publish(app, msg)


async def stats_task(app):
    while True:
        msg = stats()
        app["state"]["stats"] = msg
        await _publish(app, msg)
        await asyncio.sleep(1)


async def idle_task(app):
    """The demo's stats carry the GPU already."""
    return None


async def weather_task(app):
    while True:
        await _publish(app, weather())
        await asyncio.sleep(600)


async def calendar_task(app):
    while True:
        await _publish(app, calendar())
        await asyncio.sleep(300)


async def usage_task(app):
    from .server import publish_usage
    while True:
        app["usage"].update(usage())
        app["rt"]["usage_force"] = False
        await publish_usage(app)
        try:
            await asyncio.wait_for(app["usage_wake"].wait(), 60)
        except asyncio.TimeoutError:
            pass
        app["usage_wake"].clear()


async def uptime_task(app):
    while True:
        now = time.time()
        await _publish(app, {"type": "uptime", "boot": boot_time(now), "up": int(now - boot_time(now))})
        await asyncio.sleep(60)


async def update_task(app):
    """Updates: the demo never asks the tray app or GitHub; it shows this copy as the newest."""
    u = app["updates"]
    u.checked, u.latest, u.can_install, u.error = time.time(), None, False, None
    await _publish(app, u.view())


TASKS = {"stats": stats_task, "gpu": idle_task, "weather": weather_task, "calendar": calendar_task,
         "usage": usage_task, "uptime": uptime_task, "update": update_task}


# ---------- setting it up ----------
def config(port=DEMO_PORT):
    """The demo's config.json: the example's buttons, loopback only, no mDNS, no keychain, no PC voice or mic."""
    from . import paths
    cfg = json.loads(paths.EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    cfg.update(port=port, host="127.0.0.1", mdns=False, mdns_name=DEMO_HOST, keyring=False, lhm_url="", nvml=False,
               location={"name": "Demo City", "lat": 50.0, "lon": 10.0}, markets=MARKETS, markets_provider="demo",
               calendar_url="", voice={"enabled": False}, tts={"enabled": False},
               usage={"claude": True, "claude_probe_minutes": 15, "codex": True})
    cfg["assistant"] = dict(cfg["assistant"], enabled=True, claude_path="", codex_path="")
    return cfg


def prepare(data_dir, setup_done=True):
    """A fresh data folder: this PC's name is the demo's, and (unless --setup) setup is done with every module on."""
    from . import modules
    d = Path(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    (d / "pairing.json").write_text(json.dumps({"device": {"id": "demo0000demo0000", "name": DEMO_NAME},
                                                "screens": []}), encoding="utf-8")
    if setup_done:
        (d / "setup.json").write_text(json.dumps({"done": True, "modules": {m: True for m in modules.IDS},
                                                  "provider": "ollama", "model": "demo"}), encoding="utf-8")


def _lan_url(app, req):
    """Setup's address for the tablet, as a real install shows it: the demo PC's address and the port the demo really
    listens on (on 127.0.0.1 only). That port also decides setup's "outside the usual ports" note, so the two always
    agree. Finishing setup opens the dashboard here, on this PC."""
    from . import access
    if req.path.endswith("/finish"):
        return "http://127.0.0.1:%d/" % access.own_port(req)
    return "http://%s:%d/" % (DEMO_IP, access.own_port(req))


@contextlib.contextmanager
def isolated():
    """The process-wide stand-ins (restored on exit, so tests can use them too): loopback-only name lookups, the
    demo LAN address and setup's address for the tablet, boot time, microphones, place search, calendar links,
    markets and Statsy's answers. And the OS seam itself: platform.features() returns the demo's adapter
    (platform/demo.py), so every button, key, launch, backend and autostart, also one rebuilt later by setup or
    Settings, only prints."""
    from . import access, feeds, onboard, platform, providers, server
    import psutil
    swaps = [(socket, "getaddrinfo", _loopback_only(socket.getaddrinfo)),
             (access, "lan_ipv4", lambda: [DEMO_IP]),
             (onboard, "lan_url", _lan_url),
             (psutil, "boot_time", boot_time),
             (server, "mic_list", lambda *a: {"type": "mics", "items": ["Microphone (Demo USB)"],
                                              "default": "Microphone (Demo USB)", "privacy": "Allow"}),
             (feeds, "geocode", lambda q: [dict(p) for p in PLACES]),
             (feeds, "fetch_calendar", lambda url, days=7: dict(calendar(), days=days))]
    old = [(o, n, getattr(o, n)) for o, n, _v in swaps]
    old_http, old_markets = providers.HTTP.get("ollama"), feeds.MARKET_PROVIDERS.get("demo")
    try:
        platform.enter_demo()
        for o, n, v in swaps:
            setattr(o, n, v)
        providers.HTTP["ollama"] = answers()
        feeds.MARKET_PROVIDERS["demo"] = Markets()
        yield
    finally:
        platform.leave_demo()
        for o, n, v in old:
            setattr(o, n, v)
        providers.HTTP["ollama"] = old_http
        if old_markets is None:
            feeds.MARKET_PROVIDERS.pop("demo", None)
        else:
            feeds.MARKET_PROVIDERS["demo"] = old_markets


class MemoryKeychain:
    """The demo's keychain: a dict, gone when the demo stops. Setup can save a calendar link or an API key as in a
    real install, and the OS keychain is never read or written."""

    def __init__(self):
        self.items = {}

    def get_password(self, service, user):
        return self.items.get((service, user))

    def set_password(self, service, user, value):
        self.items[(service, user)] = value

    def delete_password(self, service, user):
        self.items.pop((service, user), None)


def install(app):
    """After server.make_app (inside isolated()): the demo's tasks, media, Statsy history, to-dos, a paired demo
    screen for this PC's browser and an in-memory keychain. Buttons only print: the demo's adapter (isolated())
    stands behind each one. Returns the screen's (key, id)."""
    from aiohttp import web
    from . import access, pairing
    sec = app["pairing"].secrets
    sec.keyring, sec.where = MemoryKeychain(), "keychain"
    app["demo"] = True                  # where buttons run (server.handle, run_marker): only logged
    app["demo_tasks"] = dict(TASKS)
    app["media"] = Media()
    asst = app["assistant"]
    asst.exe, asst.exe_problem, asst.codex = None, "Claude Code isn't used in the demo", None
    t = time.time() - 600
    for q, a in HISTORY:
        asst.history += [{"role": "user", "text": q, "at": t},
                         {"role": "assistant", "text": a, "done": [], "at": t + 5, "error": None, "model": "demo",
                          "effort": None, "spoken": False, "engine": "ollama"}]
    ob = app["onboard"]
    ob.detect_ollama = lambda: {"found": True, "models": ["demo"]}
    key, screen = app["pairing"].add_screen(SCREEN, list(pairing.PERMS), "127.0.0.1")
    # the app page's Devices: one more made-up screen, shown as connected; and Health's discovery row
    _k, other = app["pairing"].add_screen(OTHER_SCREEN, list(pairing.DEFAULT_PERMS), DEMO_IP)
    app["demo_online"] = [other["id"]]
    app["rt"].setdefault("mdns", {"ok": True, "host": DEMO_HOST + ".local"})
    if ob.state.done:
        ob.state.owner = screen["id"]
        ob.state.save()
        for text, done in TODOS:
            app["todo"].apply({"op": "add", "text": text}, "owner")
            if done:
                app["todo"].apply({"op": "toggle", "id": app["todo"].view()["items"][-1]["id"]}, "owner")

    @web.middleware
    async def door(req, handler):
        """This PC's browser opens the dashboard as the demo screen: no pairing. Only on loopback (the demo
        listens nowhere else), and the key goes in the URL fragment, which never reaches a server.
        And /app, the PC's app page, opens as the tray window does: with this run's owner token in the fragment
        (a local session is never a cookie, so there is nothing to set on the way out)."""
        if req.method == "GET" and req.path == "/" and "demo" not in req.query and access.is_loopback(req.remote) \
                and ob.state.done:
            raise web.HTTPFound("/?%s#k=%s&i=%s" % (urlencode(dict(req.query, demo="1")), key, screen["id"]))
        if req.method == "GET" and req.path == "/app" and "demo" not in req.query and access.is_loopback(req.remote):
            raise web.HTTPFound("/app?demo=1#owner=%s" % req.app["owner_token"])
        return await handler(req)
    app.middlewares.append(door)
    return key, screen["id"]


def sweep(tmp=None):
    """Deletes the folders of earlier demos whose process is gone (a demo that was killed can't delete its own).
    Only statspad-demo-<pid>-* folders in the temp folder, never anything else."""
    import psutil
    base = Path(tmp or tempfile.gettempdir())
    for d in base.glob("statspad-demo-*-*"):
        pid = d.name.split("-")[2]
        if d.is_dir() and pid.isdigit() and not psutil.pid_exists(int(pid)):
            shutil.rmtree(d, ignore_errors=True)


def run(port=DEMO_PORT, setup=False, open_browser=True, app_page=False):
    """`statspad demo`: build it in a temporary folder, serve on 127.0.0.1, delete the folder when it stops.
    app_page (`--app`): open the PC's app page (/app) instead of the dashboard."""
    from aiohttp import web
    from . import onboard, server
    os.environ["STATSPAD_FAKE_PC"] = "1"          # stand-in volume, windows, clipboard, batteries, Remote, autostart
    sweep()
    data = Path(tempfile.mkdtemp(prefix="statspad-demo-%d-" % os.getpid()))
    try:
        with isolated():
            prepare(data, setup_done=not setup)
            cfg = config(port)
            (data / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
            app = server.make_app(cfg, data, cfg_path=data / "config.json")
            app["rt"]["port"] = port
            install(app)
            url = "http://127.0.0.1:%d/%s" % (port, "setup" if setup else "app" if app_page else "")
            print("Statspad demo on %s (made-up data, nothing real; Ctrl+C stops it and deletes it)" % url)
            if open_browser and onboard.may_open_browser():
                async def opener(app):
                    asyncio.get_running_loop().call_later(1.0, lambda: webbrowser.open(url))
                app.on_startup.append(opener)
            web.run_app(app, host="127.0.0.1", port=port, print=None, access_log=None)
    finally:
        shutil.rmtree(data, ignore_errors=True)
    return 0
