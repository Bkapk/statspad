# SPDX-License-Identifier: AGPL-3.0-or-later
"""Statspad server: live PC stats + allow-listed actions, one aiohttp port (http + ws)."""
import asyncio
import json
import re
import secrets
import socket
import sys
import time
import warnings
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil
from aiohttp import WSMsgType, web

from . import (access, app_window, battery, discovery, feeds, layout, macros, media, modules, onboard, pairing, paths, pc, platform,
               net, ports, providers, remote, settings, shell, tts, updates, voice)
from . import __version__
from .assistant import Assistant
from .settings import Settings
from .todo import Todo, trusted as todo_trusted

warnings.filterwarnings("ignore", message=".*web.AppKey.*")

# ---------- key events (Windows virtual-key codes; statspad.platform sends them) ----------
MODS = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
        "control": 0x11, "opt": 0x12, "option": 0x12, "cmd": 0x5B, "command": 0x5B}   # cmd = the Win key's code (macOS: Command)
NAMED = {"esc": 0x1B, "enter": 0x0D, "tab": 0x09, "space": 0x20, "backspace": 0x08,
         "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
         "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "printscreen": 0x2C}
MEDIA = {"play_pause": 0xB3, "next": 0xB0, "prev": 0xB1, "stop": 0xB2}
VOLUME = {"up": 0xAF, "down": 0xAE, "mute": 0xAD}
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2E, 0x5B}
ICONS = {"play", "next", "prev", "vol_up", "vol_down", "mute", "app", "terminal", "folder",
         "browser", "keyboard", "lock", "screenshot", "activity", "mic", "bolt"}


def parse_combo(s):
    vks = []
    for p in s.lower().split("+"):
        p = p.strip()
        if p in MODS:
            vks.append(MODS[p])
        elif p in NAMED:
            vks.append(NAMED[p])
        elif re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", p):
            vks.append(0x70 + int(p[1:]) - 1)
        elif len(p) == 1 and p.isascii() and p.isalnum():
            vks.append(ord(p.upper()))
        else:
            raise ValueError("unknown key %r in %r" % (p, s))
    return vks


def press(vks):
    """Key down in order, up in reverse, through this OS's adapter (statspad.platform)."""
    platform.features().press(vks, EXTENDED)


def lock_workstation():
    """Lock the PC through this OS's adapter (Windows: LockWorkStation; injected Win+L is ignored)."""
    platform.features().lock()


LOCK = lambda: lock_workstation()  # tests swap this for a stand-in; never locks the PC from a test


def launch(cmd, cwd):
    """Start a launch button's program through this OS's adapter (no shell)."""
    platform.features().launch(cmd, cwd)


class _Ops:
    """What macros.py needs from here. Looked up by name when a step runs, so a test's stand-in for LOCK or press holds."""
    MEDIA, VOLUME, ICONS = MEDIA, VOLUME, ICONS
    parse_combo = staticmethod(lambda s: parse_combo(s))
    press = staticmethod(lambda vks: press(vks))
    lock = staticmethod(lambda: LOCK())


def compile_action(a):
    """Validate one config entry; return a dict with a `run` callable. Raises ValueError/KeyError."""
    t, aid = a.get("type"), a.get("id")
    if not isinstance(aid, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", aid):
        raise ValueError("id must be 1-40 chars of A-Z a-z 0-9 _ . -")
    plat = macros.entry_platform(a)
    if not macros.is_legacy(a):                    # the step format (statspad/macros.py)
        steps = macros.clean_steps(a["steps"], _Ops)
        icon = a.get("icon")
        return {"id": aid, "label": str(a.get("label", aid)), "group": str(a.get("group", "Actions")),
                "icon": icon if icon in ICONS else None, "run": macros.make_run(steps, _Ops, plat), "platform": plat,
                "steps": steps, "risky": macros.risky({"steps": steps})}
    if t == "lock" or (t == "hotkey" and a.get("keys", "").replace(" ", "").lower() == "win+l"):
        run = lambda: LOCK()
    elif t == "hotkey":
        vks = parse_combo(a["keys"])
        run = lambda: press(vks)
    elif t == "media":
        vks = [MEDIA[a["key"]]]
        run = lambda: press(vks)
    elif t == "volume":
        vks = [VOLUME[a["key"]]]
        run = lambda: press(vks)
    elif t == "launch":
        cmd = [str(a["path"])] + [str(x) for x in a.get("args", [])]
        cwd = a.get("cwd") or None
        run = lambda: launch(cmd, cwd)
    else:
        raise ValueError("bad type %r" % t)
    icon = a.get("icon")
    return {"id": aid, "label": str(a.get("label", aid)), "group": str(a.get("group", "Actions")),
            "icon": icon if icon in ICONS else None, "run": run, "platform": plat,
            "steps": macros.legacy_steps(a), "risky": macros.risky(a)}


def load_actions(cfg):
    """The allow-list of this host's buttons: entries for this OS (or "any"). An entry for another OS is still checked
    (so a typo is found on any PC) but not offered, and stays in config.json untouched."""
    out = {}
    for a in cfg.get("actions", []):
        try:
            c = compile_action(a)
        except (KeyError, ValueError) as e:
            raise SystemExit("config: bad action %r: %s" % (a.get("id"), e))
        if not macros.runs_here(a):
            continue
        if c["id"] in out:
            raise SystemExit("config: duplicate action id %r" % c["id"])
        out[c["id"]] = c
    return out


# ---------- dispatch (who may send what is checked in access.py) ----------
def do_action(actions, msg, who="screen"):
    """Look the id up in the allow-list. Nothing the client sends is ever executed directly. One macro runs at a time
    and one screen (`who`) can press only so often (macros.Gate). A failure prints the reason, never a step's text."""
    if not isinstance(msg, dict):
        return False, "unknown action"
    aid = msg.get("action")
    a = actions.get(aid) if isinstance(aid, str) else None
    if a is None:
        return False, "unknown action"
    try:
        done, why = macros.GATE.run(who, a["run"])
    except Exception as e:
        print("action %s failed: %s: %s" % (aid, type(e).__name__, str(e)[:120]))
        return False, macros.reason_of(e) or "action failed"
    if not done:
        print("action %s refused: %s" % (aid, why))
        return False, why
    return True, None


def demo_action(actions, msg):
    """do_action in the demo (app["demo"]): the same allow-list answer, and the button is only logged, never run.
    A second lock behind the demo's adapter."""
    aid = msg.get("action") if isinstance(msg, dict) else None
    if not isinstance(aid, str) or aid not in actions:
        return False, "unknown action"
    print("demo: %s pressed (nothing runs in the demo)" % aid)
    return True, None


# ---------- GPU via LibreHardwareMonitor's web server (optional) ----------
def _num(s):
    m = re.match(r"\s*(-?\d+(?:[.,]\d+)?)\s*(\S*)", s or "")
    return (float(m.group(1).replace(",", ".")), m.group(2)) if m else (None, "")


def parse_gpu(root):
    """First GPU's core load, temperature and memory from LHM's data.json tree."""
    gpu = {"name": None, "load": None, "temp": None, "vram_used_mb": None, "vram_total_mb": None}

    def walk(n, path):
        kids = n.get("Children") or []
        if not kids:
            yield n, path
        for c in kids:
            yield from walk(c, path + [n.get("Text", "")])

    for leaf, path in walk(root, []):
        if len(path) < 2:
            continue
        hw = path[-2]
        if gpu["name"] not in (None, hw):
            continue
        text, group = leaf.get("Text", ""), path[-1].lower()
        v, unit = _num(leaf.get("Value"))
        if v is None:
            continue
        mb = v * 1024 if unit.upper() == "GB" else v
        if text == "GPU Core" and group == "load":
            gpu["load"] = v
        elif text in ("GPU Core", "GPU Hot Spot") and group.startswith("temp") and gpu["temp"] is None:
            gpu["temp"] = v
        elif text in ("GPU Memory Used", "D3D Dedicated Memory Used"):
            gpu["vram_used_mb"] = mb
        elif text in ("GPU Memory Total", "D3D Dedicated Memory Total"):
            gpu["vram_total_mb"] = mb
        else:
            continue
        gpu["name"] = hw
    return gpu if gpu["name"] else None


def fetch_gpu(url):
    try:
        with net.urlopen(url, 0.8) as r:
            return parse_gpu(json.loads(r.read().decode("utf-8", "replace")))
    except Exception:
        return None


# ---------- stats ----------
def _try(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


class Stats:
    def __init__(self):
        self.t = time.time()
        self.net = _try(psutil.net_io_counters)
        self.dio = _try(psutil.disk_io_counters)
        self.drives, self.drives_t = [], 0
        _try(lambda: psutil.cpu_percent(percpu=True))  # prime the counters
        self.boot = _try(psutil.boot_time, 0)

    def sample(self):
        now = time.time()
        dt = max(now - self.t, 0.001)
        self.t = now
        out = {"type": "stats", "ts": now, "cpu": None, "cores": [], "freq": None, "ram": None,
               "net": None, "io": None, "disks": [], "uptime": int(now - self.boot) if self.boot else None}
        cores = _try(lambda: psutil.cpu_percent(percpu=True), [])
        if cores:
            out["cores"] = [round(c) for c in cores]
            out["cpu"] = round(sum(cores) / len(cores), 1)
        f = _try(psutil.cpu_freq)
        if f and f.current:
            out["freq"] = round(f.current)
        vm = _try(psutil.virtual_memory)
        if vm:
            out["ram"] = {"used": vm.total - vm.available, "total": vm.total}
        net = _try(psutil.net_io_counters)
        if net and self.net:
            out["net"] = {"up": max(0, (net.bytes_sent - self.net.bytes_sent) / dt),
                          "down": max(0, (net.bytes_recv - self.net.bytes_recv) / dt)}
        self.net = net or self.net
        dio = _try(psutil.disk_io_counters)
        if dio and self.dio:
            out["io"] = {"read": max(0, (dio.read_bytes - self.dio.read_bytes) / dt),
                         "write": max(0, (dio.write_bytes - self.dio.write_bytes) / dt)}
        self.dio = dio or self.dio
        if now - self.drives_t > 10:  # capacity changes slowly
            self.drives_t = now
            self.drives = self._drives()
        out["disks"] = self.drives
        return out

    @staticmethod
    def _drives():
        res = []
        for p in _try(psutil.disk_partitions, []):
            if "fixed" not in p.opts:
                continue
            u = _try(lambda: psutil.disk_usage(p.mountpoint))
            if u:
                res.append({"name": p.mountpoint.rstrip("\\"), "used": u.used, "total": u.total})
        return res


class Nvml:
    """NVIDIA's own driver library (nvidia-ml-py): load, VRAM and temperature in ~2 ms, no extra app needed."""
    def __init__(self):
        self.n = self.h = None
        try:
            import pynvml
            pynvml.nvmlInit()
            self.n, self.h = pynvml, pynvml.nvmlDeviceGetHandleByIndex(0)
            name = pynvml.nvmlDeviceGetName(self.h)
            self.name = name.decode() if isinstance(name, bytes) else name
        except Exception:
            self.n = None

    def read(self):
        if not self.n:
            return None
        try:
            n, h = self.n, self.h
            u, m = n.nvmlDeviceGetUtilizationRates(h), n.nvmlDeviceGetMemoryInfo(h)
            return {"name": self.name, "load": float(u.gpu), "temp": float(n.nvmlDeviceGetTemperature(h, 0)),
                    "vram_used_mb": round(m.used / 1048576), "vram_total_mb": round(m.total / 1048576), "source": "NVML"}
        except Exception:
            return None


async def gpu_loop(app):
    """GPU on its own task so it never slows the stats tick. NVML first (NVIDIA driver, always there with an
    NVIDIA card); LibreHardwareMonitor's web server is the fallback for other GPUs. A refused connect to a
    missing LHM can take the full timeout on Windows, so that path backs off to 10 s."""
    sources = platform.features().gpu_sources()                   # macOS: none (Apple GPUs have no NVML)
    loop = asyncio.get_running_loop()
    url = app["cfg"].get("lhm_url") if "lhm" in sources else None
    nv = await loop.run_in_executor(None, Nvml) if app["cfg"].get("nvml", True) and "nvml" in sources else None
    while True:
        gpu = await loop.run_in_executor(None, nv.read) if nv and nv.n else None
        if gpu is None and url:
            gpu = await loop.run_in_executor(None, fetch_gpu, url)
            if gpu:
                gpu["source"] = "LibreHardwareMonitor"
        app["state"]["gpu"] = gpu
        if gpu is None and not url and not (nv and nv.n):
            return
        await asyncio.sleep(1 if gpu else 10)


async def stats_loop(app):
    stats = Stats()
    nxt = time.monotonic()
    while True:
        nxt += 1
        await asyncio.sleep(max(0, nxt - time.monotonic()))
        if time.monotonic() - nxt > 2:  # fell far behind (PC slept): resync instead of bursting
            nxt = time.monotonic()
        try:
            msg = stats.sample()
            msg["gpu"] = app["state"].get("gpu")
            app["state"]["stats"] = msg
            await publish(app, msg)
        except Exception as e:  # the loop must never die
            print("stats error:", e)


async def _nothing():
    return None


def publish(app, msg):
    """Remember the latest message of its type (sent to new clients) and push it to everyone. Nothing at all while
    the module that pushes this type is off: work that finishes after the switch can't refill the cache (W4)."""
    if not modules.push_on(app, msg["type"]):
        return _nothing()
    msg = dict({"type": msg["type"]}, **msg)            # "type" first: access.may_receive reads it from the text
    text = json.dumps(msg, separators=(",", ":"), ensure_ascii=False)
    app["state"]["msg"][msg["type"]] = text
    return broadcast(app, text)


async def broadcast(app, text):
    """To every signed-in screen that may see this type (access.OUT_PERM: no clipboard text without remote, no
    chat or voice without assistant)."""
    for ws in list(app["clients"]):
        if not access.may_receive(app, ws, text):
            continue
        try:
            await ws.send_str(text)
        except Exception:
            app["clients"].discard(ws)


async def poll(app, name, fn, ok_every, err_every, wrap):
    """Generic slow feed: run fn in a thread, publish wrap(result); back off on errors."""
    loop = asyncio.get_running_loop()
    feeds_seen = app["rt"].setdefault("feeds", {})            # the last result of each feed, for health.py
    while True:
        try:
            res = await loop.run_in_executor(None, fn)
            await publish(app, wrap(res))
            feeds_seen[name] = {"at": time.time()}
            wait = ok_every(res) if callable(ok_every) else ok_every
        except Exception as e:
            print("%s: %s" % (name, str(e)[:160]))
            feeds_seen[name] = {"at": time.time(), "error": str(e)[:160] or type(e).__name__}
            wait = err_every
        await asyncio.sleep(wait)


def markets_every(res):
    return 60 if any(q.get("open") for q in res or []) else 600


async def usage_loop(app):
    """Codex: read its own session logs every minute. Claude: a tiny headless call every N minutes
    (and every assistant reply) returns the subscription's usage windows."""
    loop, last_probe = asyncio.get_running_loop(), 0
    while True:
        cfg = app["settings"].get("usage")
        every = cfg["probe_minutes"] * 60
        app["usage_wake"].clear()
        try:
            app["usage"]["codex"] = await loop.run_in_executor(None, feeds.codex_usage) if cfg["codex"] else None
            app["usage"]["plan"] = await loop.run_in_executor(None, feeds.claude_plan) if cfg["claude"] else None
            forced = app["rt"].get("usage_force", False)
            if cfg["claude"] and (forced or time.time() - last_probe > every):
                last_probe = time.time()
                if not await app["assistant"].probe(lambda ev: set_claude_usage(app, ev)):
                    app["usage"]["claude_note"] = app["assistant"].status() or "Couldn't read Claude usage"
            app["rt"]["usage_force"] = False
            await publish_usage(app)
        except Exception as e:
            app["rt"]["usage_force"] = False
            print("usage:", str(e)[:160])
        try:
            await asyncio.wait_for(app["usage_wake"].wait(), 60)
        except asyncio.TimeoutError:
            pass


def set_claude_usage(app, ev):
    u = feeds.claude_usage_from_event(ev)
    if u:
        app["usage"]["claude"], app["usage"]["claude_note"] = u, None


def publish_usage(app):
    u, s = app["usage"], app["settings"].get("usage")
    return publish(app, {"type": "usage", "claude": u.get("claude") if s["claude"] else None,
                         "claude_plan": u.get("plan") if s["claude"] else None,
                         "refreshed": app["rt"].get("usage_refreshed", 0),
                         "claude_note": u.get("claude_note") if s["claude"] else "Claude usage is off in Settings",
                         "codex": u.get("codex") if s["codex"] else None, "probe_minutes": s["probe_minutes"],
                         "refreshing": bool(app["rt"].get("usage_force"))})


# ---------- PC controls: volume, outputs, windows, clipboard (pc.py holds the rules) ----------
PC_TYPES = ("volume", "mute", "audio_out", "audio", "windows", "focus", "clipboard")
PC_MODULE = {"volume": "volume", "mute": "volume", "audio_out": "volume", "audio": "volume", "windows": "windows",
             "focus": "windows", "clipboard": "clipboard"}


def pc_owned(app, mid, fn, *a):
    """A PC call on the worker thread, owned by module mid (modules.owned: dropped if the module went off)."""
    return modules.owned(app, mid, asyncio.get_running_loop().run_in_executor(app["pc_pool"], fn, *a))


async def publish_audio(app, with_outputs=True):
    s = await pc_owned(app, "volume", app["audio"].state, with_outputs)
    old = json.loads(app["state"]["msg"].get("audio") or "{}")
    if not with_outputs:
        s["outputs"] = old.get("outputs", [])
    msg = dict(s, type="audio")
    if msg != old:
        await publish(app, msg)


async def audio_loop(app):
    """Volume and mute every 1.5 s (a few ms of COM), the output list every 12 s; pushes only changes."""
    n = 0
    while True:
        try:
            if app["clients"] or n == 0:
                await publish_audio(app, n % 8 == 0)
                n += 1
        except modules.Stale:
            pass
        except Exception as e:
            print("audio:", str(e)[:160])
            await asyncio.sleep(10)
        await asyncio.sleep(1.5)


async def publish_windows(app):
    msg = {"type": "windows", "items": await pc_owned(app, "windows", app["wins"].list)}
    if json.dumps(msg, separators=(",", ":"), ensure_ascii=False) != app["state"]["msg"].get("windows"):
        await publish(app, msg)


async def windows_loop(app):
    while True:
        try:
            if app["clients"]:
                await publish_windows(app)
        except modules.Stale:
            pass
        except Exception as e:
            print("windows:", str(e)[:160])
        await asyncio.sleep(3)


async def clip_loop(app):
    """Only while the Clipboard switch in Settings is on: push the PC's clipboard text when it changes."""
    was_on = None
    while True:
        on = app["settings"].get("features", "clipboard")
        try:
            if on != was_on:
                app["clip"].last_seq = None
                if not on:
                    await publish(app, {"type": "clipboard", "on": False, "text": ""})
            was_on = on
            if on and app["clip"].changed():
                text = await pc_owned(app, "clipboard", app["clip"].get)
                if text is not None:
                    await publish(app, {"type": "clipboard", "on": True, "text": text, "at": time.time()})
        except modules.Stale:
            pass
        except Exception as e:
            print("clipboard:", str(e)[:160])
        await asyncio.sleep(1)


async def handle_pc(app, ws, t, msg):
    """volume / mute / audio_out / audio / windows / focus / clipboard. Bad input never reaches Windows (pc.py)."""
    err, mid = None, PC_MODULE[t]
    try:
        if t in ("volume", "mute", "audio_out", "audio") and not app.get("audio"):
            raise ValueError("Audio control is unavailable")
        if t in ("windows", "focus") and not app.get("wins"):
            raise ValueError("Window control is unavailable")
        if t == "volume":
            await pc_owned(app, mid, app["audio"].set_volume, msg.get("value"))
            await publish_audio(app, False)
        elif t == "mute":
            await pc_owned(app, mid, app["audio"].set_mute, msg.get("on"))
            await publish_audio(app, False)
        elif t == "audio_out":
            await pc_owned(app, mid, app["audio"].set_default, msg.get("id"))
            await publish_audio(app, True)
        elif t == "audio":
            await publish_audio(app, True)
        elif t == "windows":
            await publish_windows(app)
        elif t == "focus":
            if not await pc_owned(app, mid, app["wins"].focus, msg.get("id")):
                err = "Windows didn't bring it to the front"
            await publish_windows(app)
        elif t == "clipboard":
            if not app["settings"].get("features", "clipboard") or not app.get("clip"):
                raise ValueError("Clipboard is off in Settings")
            await pc_owned(app, mid, app["clip"].set, msg.get("text"))
    except modules.Stale:
        return                          # its module went off while it ran: no message, no cache, no error
    except ValueError as e:
        err = str(e)
    except Exception as e:
        print("%s failed: %s" % (t, str(e)[:160]))
        err = "That didn't work on the PC"
    if t not in ("audio", "windows") or err:
        await ws.send_json({"type": "result", "action": t, "ok": not err, "error": err})


async def media_loop(app):
    """Reads this OS's media backend once a second (Windows media session, macOS Music/Spotify); pushes only when
    something visible changed."""
    m, last, last_t = app["mctl"], None, 0
    while True:
        try:
            snap = await m.read()
            key = json.dumps({k: snap.get(k) for k in ("app", "title", "artist", "status", "art", "dur",
                                                        "can_seek", "can_next", "can_prev")})
            drift = snap.get("status") == "playing" and last and abs(
                snap["pos"] - (last["pos"] + (snap["at"] - last["at"]))) > 2
            if key != getattr(media_loop, "_key", None) or drift or time.time() - last_t > 15 or (
                    snap.get("status") != "playing" and last and snap.get("pos") != last.get("pos")):
                media_loop._key, last_t = key, time.time()
                await publish(app, snap)
            last = snap
        except Exception as e:
            print("media:", str(e)[:160])
            await asyncio.sleep(5)
        await asyncio.sleep(1)


async def media_refresh(app, delays=(0.15, 0.8)):
    """After a press: read the real session state soon, so the iPad's optimistic state is corrected. Media's own
    work (modules.spawn): turning Media off cancels the reads still to come."""
    for d in delays:
        await asyncio.sleep(d)
        try:
            snap = await modules.owned(app, "media", app["mctl"].read())
            media_loop._key = None
            await publish(app, snap)
        except modules.Stale:
            return
        except Exception as e:
            print("media refresh:", str(e)[:120])


async def battery_loop(app):
    """Wireless devices' battery (battery.py) every 30 s, on a worker thread; pushes only changes."""
    loop, b, last = asyncio.get_running_loop(), app["battery"], None
    while True:
        try:
            if app["clients"] or last is None:
                devs = await loop.run_in_executor(None, b.read) or []
                msg = {"type": "battery", "devices": devs}
                if msg != last:
                    last = msg
                    await publish(app, msg)
        except Exception as e:
            print("battery:", str(e)[:160])
        await asyncio.sleep(30)


async def remote_loop(app):
    """Turns the Remote off after the set minutes without input and tells every iPad."""
    while True:
        await asyncio.sleep(1)
        if app["remote"].expired():
            print("remote: off (no input for %d min)" % app["remote"].minutes)
            await publish(app, app["remote"].state())


async def todo_loop(app):
    """Rolls the list over at midnight even when nobody touches it."""
    while True:
        await asyncio.sleep(30)
        if app["todo"].roll():
            await publish(app, app["todo"].view())


def feed_job(app, name):
    """Coroutine for a feed whose inputs come from Settings (restarted when they change)."""
    st = app["settings"]
    if name == "weather":
        loc = st.get("location")
        return poll(app, "weather", lambda: feeds.fetch_weather(loc), 600, 120, lambda w: dict(w, type="weather"))
    if name == "markets":
        mk = st.get("markets")
        src = feeds.markets_provider(app["cfg"])
        return poll(app, "markets", lambda: src.quotes(mk), markets_every, 120,
                    lambda q: {"type": "markets", "items": q, "updated": time.time()})
    if name == "usage":
        return usage_loop(app)
    raise KeyError(name)


def restart_job(app, name):
    old = app["jobs"].pop(name, None)
    if old:
        old.cancel()
    if name == "markets":
        app["charts"].clear()
    if name in ("weather", "markets") and not app["settings"].get("location" if name == "weather" else "markets"):
        app["state"]["msg"].pop(name, None)
        return
    owner = modules.owner_of_task(name)
    if owner and not modules.is_on(app, owner.id):      # its module is off: no polling, no network (W4)
        app["state"]["msg"].pop(name, None)
        return
    demo = app.get("demo_tasks", {}).get(name)          # `statspad demo`: made-up data instead (demo.py)
    if name == "calendar" and demo is None:  # the secret iCal link stays on the PC; only events go to the iPad
        url, days = app["onboard"].calendar_url(), app["settings"].get("calendar", "days")
        if url:
            app["jobs"][name] = asyncio.ensure_future(poll(
                app, "calendar", lambda: feeds.fetch_calendar(url, days), 600, 180,
                lambda v: dict(v, type="calendar", set=True, updated=time.time())))
        else:
            app["state"]["msg"]["calendar"] = json.dumps({"type": "calendar", "set": False, "events": [], "next": None})
        return
    app["jobs"][name] = asyncio.ensure_future(demo(app) if demo else feed_job(app, name))


def media_task(app):
    if not app["media"].available:
        return None
    if not app.get("mctl"):
        app["mctl"] = media.Controller(app["media"])
    return media_loop(app)


def media_off(app):
    """Media went off: its controller thread stops (media_task makes a new one when Media is turned on)."""
    c = app.pop("mctl", None)
    if c:
        c.close()


def assistant_off(app):
    """Statsy went off: a reply being written (the CLI), a voice conversation, an open mic and PC speech stop."""
    app["assistant"].cancel()
    c = app["talk"].get("conv")
    if c and c.get("task"):
        c["task"].cancel()
    v = app["voice"]
    if v.state != "idle":               # listening or transcribing: the session ends here. A transcription still on
        v.cancel()                      # its worker thread returns Stale (voice_stop) and leaves the state alone, so a
    v.state = "idle"                    # newer recording after "on" isn't overwritten
    # what a screen gets on "on" again: idle (the hello carries v.state; this is the replayed message)
    app["state"]["msg"]["voice_state"] = json.dumps({"type": "voice_state", "state": "idle", "engine": v.engine},
                                                    separators=(",", ":"))
    app["tts"].stop_pc()


def remote_off(app):
    """Remote went off: the trackpad stops taking input; turning the module on again needs the switch again."""
    if app["remote"].active:
        app["remote"].turn_off("switch")


# What a module holds besides its tasks and its requests in flight, released when it goes off (sync_modules)
ON_OFF = {"media": media_off, "assistant": assistant_off, "remote": remote_off}


# Background work by task name (modules.REGISTRY says which module runs which). Feeds restart on Settings changes.
TASKS = {"stats": stats_loop, "gpu": gpu_loop, "media": media_task, "audio": audio_loop, "battery": battery_loop,
         "remote": remote_loop, "todo": todo_loop, "windows": windows_loop, "clipboard": clip_loop,
         "tts": lambda app: tts_warm(app)}         # defined further down
FEEDS = ("weather", "markets", "usage", "calendar")


def start_task(app, name):
    if name in FEEDS:
        restart_job(app, name)
        return
    owner = modules.owner_of_task(name)
    fn = app.get("demo_tasks", {}).get(name) or (owner.run.get(name) if owner else None) or TASKS[name]
    coro = fn(app)
    if coro is not None:
        app["jobs"][name] = asyncio.ensure_future(coro)


def stop_task(app, name):
    t = app["jobs"].pop(name, None)
    if t:
        t.cancel()
    if name in FEEDS:
        app["state"]["msg"].pop(name, None)
    else:                                        # a screen that connects later gets no stale data from it
        for typ in getattr(modules.owner_of_task(name), "pushes", ()):
            app["state"]["msg"].pop(typ, None)
    if name == "markets":
        app["charts"].clear()


def sync_modules(app):
    """Every task of a module that is on runs; every task of one that is off (or can't run here) is cancelled."""
    started, stopped = [], []
    for mid in modules.note_states(app):         # went off: its requests in flight are cancelled, then its parts
        modules.cancel_work(app, mid)
        off = ON_OFF.get(mid)
        if off:
            off(app)
    for m in modules.REGISTRY:
        on = modules.is_on(app, m.id)
        for name in m.tasks:
            running = name in app["jobs"]          # a one-off task that finished (tts, gpu) stays until "off"
            t = app["jobs"].get(name)
            if on and t is not None and t.done() and not t.cancelled() and t.exception() is not None:
                print("modules: task %s crashed (%s: %s); restarting" % (name, type(t.exception()).__name__,
                                                                         str(t.exception())[:160]))
                app["jobs"].pop(name)
                running = False
            if on and not running:
                start_task(app, name)
                if name in app["jobs"]:
                    started.append(name)
            elif not on and name in app["jobs"]:
                stop_task(app, name)
                stopped.append(name)
    if started or stopped:
        print("modules: " + "; ".join(([("started " + ", ".join(started))] if started else []) +
                                      ([("stopped " + ", ".join(stopped))] if stopped else [])))


async def start_stats(app):
    if not app.get("battery"):
        await publish(app, {"type": "battery", "devices": [], "off": True})
    await publish(app, app["remote"].state())
    if not app["onboard"].calendar_url():
        await publish(app, {"type": "calendar", "set": False, "events": [], "next": None})
    app["usage_wake"] = asyncio.Event()
    sync_modules(app)                                # every background loop belongs to a module (modules.py)
    yield
    if app["talk"].get("conv"):
        app["talk"]["conv"]["task"].cancel()
    app["tts"].stop_pc()
    for t in list(app["jobs"].values()):
        t.cancel()
    if app["assistant"].proc:
        app["assistant"].proc.kill()
    await app["assistant"].close()
    app["voice"].close()
    if app.get("audio"):
        app["audio"].close()
    app["pc_pool"].shutdown(wait=False)
    app["tts_pool"].shutdown(wait=False)
    if app.get("mctl"):
        app["mctl"].close()


# ---------- web ----------
NO_CACHE = {"Cache-Control": "no-cache"}


ICON_CACHE = {"Cache-Control": "max-age=86400"}


async def index(req):
    # first run: the setup page (PC, or a tablet with the setup code). Not for a pairing link (/?pair=1#pair=CODE,
    # from the setup page's or `statspad pair`'s QR): that screen pairs on the dashboard while setup is still open.
    if not onboard.done(req.app) and req.query.get("pair") != "1":
        raise web.HTTPFound("/setup")
    return web.FileResponse(paths.web_dir() / "index.html", headers=NO_CACHE)


async def grid_js(req):
    """The Home grid packer, shared by the dashboard and the PC app's Home layout page (web/grid.js, ES5)."""
    return web.FileResponse(paths.web_dir() / "grid.js",
                            headers=dict(NO_CACHE, **{"Content-Type": "application/javascript; charset=utf-8"}))


async def pair_page(req):
    """/p#t=...: the pairing link from a QR. The dashboard pairs from the fragment, also while setup is open."""
    return web.FileResponse(paths.web_dir() / "index.html", headers={"Cache-Control": "no-store"})


def icon_file(name):
    """Brand icons (web/icons, from docs/press). Old fixed URLs that iOS asks for map onto them."""
    async def handler(req):
        return web.FileResponse(paths.web_dir() / "icons" / name, headers=ICON_CACHE)
    return handler


async def manifest(req):
    return web.FileResponse(paths.web_dir() / "manifest.webmanifest",
                            headers=dict(ICON_CACHE, **{"Content-Type": "application/manifest+json"}))


async def art(req):
    """Current album art as a small JPEG (resized on the PC). Needs a live session's ticket (?t=)."""
    if not access.ticket_ok(req):
        raise web.HTTPUnauthorized(text="not signed in")
    a = req.app["media"].art
    if not a or not a[1] or a[0] != req.query.get("k"):
        raise web.HTTPNotFound()
    return web.Response(body=a[1], content_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


async def winicon(req):
    """A window's icon, only for a handle that is in a fresh window list."""
    if not access.ticket_ok(req):
        raise web.HTTPUnauthorized(text="not signed in")
    png = None
    try:
        if req.app.get("wins") and modules.is_on(req.app, "windows"):
            png = await pc_owned(req.app, "windows", req.app["wins"].icon, int(req.query.get("id", "")))
    except (ValueError, modules.Stale):
        pass
    if not png:
        raise web.HTTPNotFound()
    return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


def _ago(ts, now):
    """'in 2 h 10 min' / 'in 3 days' for a reset time."""
    s = max(0, int(ts - now))
    if s >= 2 * 86400:
        return "in %d days" % round(s / 86400.0)
    h, m = s // 3600, (s % 3600) // 60
    return "in " + ("%d h %d min" % (h, m) if h else "%d min" % max(1, m))


def _clean(s, n=80):
    return " ".join(str(s or "").replace("[[", "(").replace("]]", ")").split())[:n]


def context_text(app, now=None):
    """Compact live snapshot for the assistant, one fact per line (cheaper and clearer than JSON)."""
    now = now or time.time()
    st, msgs, sv = app["state"].get("stats") or {}, app["state"]["msg"], app["settings"].value

    def m(t):
        try:
            return json.loads(msgs[t]) if t in msgs else None
        except ValueError:
            return None
    lt = time.localtime(now)
    tomorrow = time.localtime(now + 86400)
    out = ["As of: %s (snapshot taken now)" % time.strftime("%A %d %B %Y, %H:%M", lt)]
    if sv.get("name"):
        out.append("User's name: " + _clean(sv["name"], 40))
    gpu, ram = st.get("gpu") or {}, st.get("ram")
    if st:
        pc_line = "PC: CPU %s%%" % st.get("cpu")
        if ram:
            pc_line += ", RAM %.1f of %.0f GB" % (ram["used"] / 2**30, ram["total"] / 2**30)
        if gpu.get("load") is not None:
            pc_line += ", GPU %s%%%s" % (gpu["load"], " at %s°C" % gpu["temp"] if gpu.get("temp") is not None else "")
        if st.get("uptime"):
            pc_line += ", up %.1f h" % (st["uptime"] / 3600)
        out.append(pc_line)
    med = m("media")
    if med and med.get("title"):
        out.append("Now playing: %s%s (%s, %s)" % (_clean(med["title"]), " by " + _clean(med["artist"]) if med.get("artist") else "",
                                                   _clean(med.get("app"), 30), med.get("status") or "?"))
    else:
        out.append("Now playing: nothing")
    au = m("audio")
    if au and au.get("volume") is not None:
        dev = next((o["name"] for o in au.get("outputs") or [] if o.get("default")), None)
        out.append("Volume: %s%%%s%s" % (au["volume"], " (muted)" if au.get("muted") else "",
                                         ", output " + _clean(dev, 60) if dev else ""))
    w = m("weather")
    if w and w.get("temp") is not None:
        out.append("Weather in %s now: %s°C (feels %s°C), %s, wind %s km/h, humidity %s%%" % (
            _clean(w.get("name"), 40), w["temp"], w.get("feels"), w.get("text"), w.get("wind"), w.get("humidity")))
        for d in w.get("days", [])[:3]:
            dl = time.localtime(d["t"])
            name = "Today" if dl[:3] == lt[:3] else "Tomorrow" if dl[:3] == tomorrow[:3] else time.strftime("%A", dl)
            text = feeds.WMO.get(d.get("code"), "")
            line = "%s: %s, %s to %s°C, rain chance %s%%" % (name, text or "?", d.get("lo"), d.get("hi"), d.get("rain"))
            if name == "Today" and d.get("rise") and d.get("set"):
                line += ", sunrise %s, sunset %s" % (time.strftime("%H:%M", time.localtime(d["rise"])),
                                                     time.strftime("%H:%M", time.localtime(d["set"])))
            out.append(line)
    mk = m("markets")
    if mk and mk.get("items"):
        out.append("Markets: " + "; ".join(
            "%s %s%s" % (_clean(q.get("label"), 20), q.get("price"),
                         " (%+.2f%% today)" % q["pct"] if q.get("pct") is not None else "")
            for q in mk["items"][:8]))
    us = m("usage")
    if us:
        for key, label in (("claude", "Claude"), ("codex", "ChatGPT/Codex")):
            u = us.get(key) or {}
            parts = []
            for win, wl in (("session", "5-hour session"), ("week", "week")):
                x = u.get(win) or {}
                if x.get("pct") is not None:
                    r = x.get("resets")
                    parts.append("%s %s%% used%s" % (wl, round(x["pct"]), ", resets %s %s" % (
                        time.strftime("%a %H:%M", time.localtime(r)), _ago(r, now)) if isinstance(r, (int, float)) else ""))
            if parts:
                out.append("%s usage: %s" % (label, "; ".join(parts)))
    all_items = app["todo"].view().get("items") or []
    items = [i for i in all_items if todo_trusted(i)]     # only the owner's and the PC's own
    others = len(all_items) - len(items)
    out.append("To-dos today: " + ("; ".join("%s%s" % (_clean(i["text"], 80), " (done)" if i.get("done") else "")
                                             for i in items[:15]) if items else "none")
               + (" (%d more added by other screens or AI clients, not shown)" % others if others else ""))
    cal = m("calendar")
    if cal and cal.get("set"):
        ev = [e for e in cal.get("events") or [] if e.get("end", e["start"]) >= now][:5]
        if not ev and cal.get("next"):
            ev = [cal["next"]]   # nothing in the range: the first event after it (up to 60 days ahead)
        out.append("Calendar next: " + ("; ".join(
            "%s %s%s" % (time.strftime("%a %d %b", time.localtime(e["start"])) + ("" if e.get("all_day") else
                         " " + time.strftime("%H:%M", time.localtime(e["start"]))), _clean(e["title"], 60),
                         " at " + _clean(e["where"], 40) if e.get("where") else "") for e in ev) if ev else "nothing"))
    tiles = layout.tile_ids(app)                          # the default Home and every screen's own
    if "windows" in tiles or "windows" in (sv.get("pages") or []):
        wins = m("windows")
        if wins and wins.get("items"):
            out.append("Open windows: " + "; ".join(
                "%s%s" % (_clean(x.get("title"), 50), " (active)" if x.get("active") else "") for x in wins["items"][:10]))
    bat = m("battery")
    if bat and bat.get("devices"):
        out.append("Batteries: " + ", ".join("%s %s%%%s" % (_clean(d.get("name"), 30), d.get("pct"),
                                                             " charging" if d.get("charging") else "")
                                              for d in bat["devices"]))
    return "\n".join(out)


async def run_marker(app, kind, value, may_run=True, by="pc"):
    """Runs one [[run:..]] / [[todo:..]] marker from an assistant reply. Only the assistant allowlist, and only
    for a screen allowed to press buttons (macros), and only while the Macros or To-dos module is on (W4 L2)."""
    if not modules.is_on(app, "macros" if kind == "run" else "todos"):
        print("assistant: %s marker refused (module off)" % kind)
        return {"kind": kind, "id": value if kind == "run" else None, "label": value[:60], "ok": False,
                "error": "module off"}
    if kind == "run":
        a = app["actions"].get(value)
        if not may_run:
            print("assistant: action %r refused (this screen may not run buttons)" % value)
            return {"kind": "run", "id": value, "label": a["label"] if a else value, "ok": False,
                    "error": "not allowed on this screen"}
        if value not in app["assistant"].allowed or not a:
            print("assistant: refused action %r" % value)
            return {"kind": "run", "id": value, "label": value, "ok": False, "error": "not allowed"}
        try:
            if app.get("demo"):                  # the demo only logs (second lock behind its adapter)
                print("demo: %s pressed by Statsy (nothing runs in the demo)" % value)
            else:                                # one macro at a time, off the event loop (macros.Gate)
                done, why = await asyncio.get_running_loop().run_in_executor(None, macros.GATE.run, "assistant",
                                                                             a["run"])
                if not done:
                    print("assistant: action %s refused: %s" % (value, why))
            ok = True if app.get("demo") else done
        except Exception as e:
            print("assistant action %s failed: %s: %s" % (value, type(e).__name__, str(e)[:120]))
            ok = False
        print("assistant: action %s -> %s" % (value, "ok" if ok else "failed"))
        return {"kind": "run", "id": value, "label": a["label"], "ok": ok}
    ok, err = app["todo"].apply({"op": "add", "text": value}, by)       # the asker's tag, so a screen's item stays untrusted
    if ok:
        await publish(app, app["todo"].view())
    return {"kind": "todo", "label": value[:60], "ok": ok, "error": err}


def statsy_route(app):
    """Which AI answers: the provider picked in setup (setup.json). Ollama, OpenAI and Anthropic go through
    providers.py; "cli" and "none" (not picked yet: what installs before W6 did) use the CLI engine in Settings
    (Claude Code or Codex). Returns {"provider", "engine", "model", "effort"}; never the key."""
    ob = app.get("onboard")
    prov = ob.state.provider if ob else "none"
    if prov in providers.HTTP:
        return {"provider": prov, "engine": prov, "effort": None,
                "model": ob.state.model or app["assistant"].default_models.get(prov, "")}
    a = app["settings"].get("assistant")
    engine = a.get("engine", "claude")
    if engine == "codex":
        return {"provider": prov, "engine": engine, "model": a.get("codex_model"), "effort": a["effort"].get("codex")}
    return {"provider": prov, "engine": engine, "model": a["model"], "effort": a["effort"].get(a["model"])}


def statsy_key(app, engine):
    """The user's API key for OpenAI or Anthropic, read from the keychain for this one request, else None."""
    name = onboard.KEYED.get(engine)
    return app["pairing"].secrets.peek(name) if name else None


def statsy_problem(app, route=None):
    r = route or statsy_route(app)
    p = app["assistant"].status(r["engine"], r["model"], statsy_key(app, r["engine"]))
    if p and r["provider"] == "none" and r["engine"] in ("claude", "codex"):
        p += " Or pick another AI for Statsy in setup."
    return p


async def handle_ask(app, ws, text, spoken=False, speak=False, pc_mic=False):
    """One question to the chosen engine. speak=True also says the reply out loud (hold-to-talk).
    Returns the history entry."""
    asst = app["assistant"]
    r = statsy_route(app)
    engine, model, effort = r["engine"], r["model"], r["effort"]
    problem = statsy_problem(app, r) or ("Statsy is busy, try again in a moment" if asst.busy else None)
    if problem:
        entry = {"role": "assistant", "text": "", "done": [], "error": problem}
        err = json.dumps({"type": "chat_done", "entry": entry})
        await (ws.send_str(err) if ws is not None and not ws.closed else broadcast(app, err))
        return entry
    await broadcast(app, json.dumps({"type": "chat_user", "text": " ".join(text.split())[:600], "spoken": spoken},
                                    ensure_ascii=False))

    async def on_text(t):
        await broadcast(app, json.dumps({"type": "chat_partial", "text": t}, ensure_ascii=False))

    may_run = access.allows(app, ws or app["talk"].get("voice_owner"), "macros")
    by = "pc" if ws is None or pc_mic else access.sender(app, ws)                # only the PC's own mic is trusted as "pc"
    try:
        entry = await modules.owned(app, "assistant", asst.ask(
            text, app["actions"], context_text(app), on_text, lambda ev: set_claude_usage(app, ev),
            lambda k, v: run_marker(app, k, v, may_run, by), model=model, effort=effort, spoken=spoken,
            engine=engine, codex_model=model if engine == "codex" else None, key=statsy_key(app, engine)))
    except modules.Stale:
        raise                           # Statsy went off meanwhile: no reply, no error (modules.spawn ends here)
    except Exception as e:  # CLI missing at runtime, spawn failure...
        # the class name only on screens; the log keeps the message for the local CLIs, never for an HTTP provider
        # (its exceptions can carry upstream text)
        why = type(e).__name__
        print("assistant:", why if engine in providers.HTTP else "%s: %s" % (why, str(e)[:160]))
        entry = {"role": "assistant", "text": "", "done": [], "error": "Assistant failed (%s)" % why}
    await broadcast(app, json.dumps({"type": "chat_done", "entry": entry}, ensure_ascii=False))
    await publish_usage(app)
    if speak and entry.get("text") and not entry.get("error"):
        await speak_reply(app, entry["text"], ws or app["talk"].get("voice_owner"))
    return entry


# ---------- spoken replies (tts.py makes the audio on the PC) ----------
CLIPS_KEEP = 4


def store_clip(app, data):
    cid = secrets.token_hex(8)
    clips = app["clips"]
    clips[cid] = data
    for old in [k for k in clips if k != "silence"][:-CLIPS_KEEP]:
        clips.pop(old, None)
    return cid


async def speak_reply(app, text, ws=None, force=False):
    """Says a reply where Settings point: the iPad (a WAV it fetches from /tts into its <audio> player) or the
    PC speakers. Returns {"where": "pc"|"ipad"|"none", "dur": s, "wait": future of the PC playback}."""
    a = app["settings"].get("assistant")
    if not (a.get("speak", True) or force):
        return {"where": "none", "dur": 0, "wait": None}
    loop = asyncio.get_running_loop()
    try:
        res = await modules.owned(app, "assistant", loop.run_in_executor(app["tts_pool"], app["tts"].synth, text))
    except modules.Stale:
        raise
    except Exception as e:
        print("tts:", str(e)[:160])
        res = None
    target = ws if ws is not None and not ws.closed else None

    async def send(msg):
        text_msg = json.dumps(msg, ensure_ascii=False)
        await (target.send_str(text_msg) if target is not None else broadcast(app, text_msg))

    ev, evs = asyncio.Event(), app["talk"]["evs"]       # one event per clip: a later reply can't take this one's
    app["talk"]["say_id"] = None
    for old in list(evs)[:-CLIPS_KEEP]:
        del evs[old]
    if not res:  # no PC voice: the iPad's own speechSynthesis reads it
        said = tts.speakable(text)
        if not said:
            return {"where": "none", "dur": 0, "wait": None}
        app["talk"]["say_id"] = cid = "fb-" + secrets.token_hex(4)
        evs[cid] = ev
        dur = round(len(said.split()) / 2.6 + 1, 1)
        await send({"type": "say", "id": cid, "text": said, "fallback": True, "dur": dur})
        return {"where": "ipad", "dur": dur, "wait": None, "ev": ev}
    data, dur, label, ms = res
    print("tts: %.1f s of speech in %d ms (%s) -> %s" % (dur, ms, label, a.get("out", "ipad")))
    if a.get("out") == "pc":
        await send({"type": "say", "pc": True, "dur": dur, "voice": label, "ms": ms})
        # owned by Statsy: the worker starts the speaker only if Statsy is still in this on-period (its generation,
        # checked right before playing) and no stop_pc() came since; assistant_off's stop_pc() stops what plays
        gen, token = modules.generation(app, "assistant"), app["tts"].play_token()
        return {"where": "pc", "dur": dur, "wait": loop.run_in_executor(
            None, app["tts"].play_pc, data, token, lambda: modules.still_on(app, "assistant", gen))}
    app["talk"]["say_id"] = cid = store_clip(app, data)
    evs[cid] = ev
    await send({"type": "say", "id": cid, "dur": dur, "voice": label, "ms": ms, "bytes": len(data), "text": tts.speakable(text)})
    return {"where": "ipad", "dur": dur, "wait": None, "ev": ev}


async def wait_spoken(app, r):
    """Until the reply has been heard: PC playback done, or the iPad says its clip ended (or dur + 6 s)."""
    if r["where"] == "pc" and r["wait"] is not None:
        try:
            await r["wait"]
        except Exception as e:
            print("tts: PC playback failed:", str(e)[:120])
    elif r["where"] == "ipad":
        try:
            await asyncio.wait_for(r["ev"].wait(), r["dur"] + 6)
        except asyncio.TimeoutError:
            pass


async def tts_clip(req):
    """A spoken reply as WAV. iOS Safari plays media only from servers that answer Range requests (206)."""
    cid = req.query.get("id", "")                # the 0.1 s silence only unlocks iOS audio; replies need assistant
    if not access.ticket_ok(req, "view" if cid == "silence" else "assistant"):
        raise web.HTTPUnauthorized(text="not signed in")
    data = req.app["clips"].get(cid)
    if data is None:
        raise web.HTTPNotFound()
    total = len(data)
    hdr = {"Accept-Ranges": "bytes", "Cache-Control": "no-store", "Content-Type": "audio/wav"}
    m = re.match(r"bytes=(\d*)-(\d*)$", (req.headers.get("Range") or "").strip())
    if m and (m.group(1) or m.group(2)):
        if m.group(1):
            start = int(m.group(1))
            end = min(int(m.group(2)), total - 1) if m.group(2) else total - 1
        else:
            start, end = max(0, total - int(m.group(2))), total - 1
        if start >= total or start > end:
            raise web.HTTPRequestRangeNotSatisfiable(headers={"Content-Range": "bytes */%d" % total})
        hdr["Content-Range"] = "bytes %d-%d/%d" % (start, end, total)
        return web.Response(status=206, body=data[start:end + 1], headers=hdr)
    return web.Response(body=data, headers=hdr)


async def tts_warm(app):
    """Loads the PC voice in the background at start (Piper takes ~1 s), then tells the iPads."""
    await asyncio.get_running_loop().run_in_executor(app["tts_pool"], app["tts"].load)
    print("tts:", app["tts"].status())
    await publish(app, dict({"type": "tts"}, **app["tts"].status()))


# ---------- hold-to-talk ----------
async def set_voice(app, state, **extra):
    app["voice"].state = state
    if "error" in extra:
        extra["at"] = time.time()  # a replayed old error (new iPad connecting) is ignored by the page
    await publish(app, dict({"type": "voice_state", "state": state, "engine": app["voice"].engine}, **extra))


async def voice_meter(app):
    """While the PC mic is open: level ~12 times a second for the orb; stops itself after 30 s."""
    v = app["voice"]
    while v.state == "listening" and not v.continuous:
        await broadcast(app, '{"type":"voice_level","level":%.3f,"t":%.1f}' % (v.level, v.elapsed()))
        if v.elapsed() >= voice.MAX_SECONDS:
            modules.spawn(app, "assistant", voice_stop(app))
            return
        await asyncio.sleep(0.08)


async def voice_stop(app):
    v = app["voice"]
    if v.state != "listening" or v.continuous:
        return
    short = v.elapsed() < voice.MIN_SECONDS and not v.fake_wav
    t0 = time.perf_counter()
    pcm = v.stop()
    if short or pcm is None or len(pcm) < voice.RATE * voice.MIN_SECONDS:
        await set_voice(app, "idle", note="Hold the button while you speak")
        return
    if v.silent():
        mic = v.mic or voice.default_input() or "the default microphone"
        print("voice: silence from %s (peak %d)" % (mic, v.last_peak))
        await set_voice(app, "idle", code="silent",
                        error="The PC mic (%s) sent only silence. Pick another microphone in Settings > Voice, "
                              "or turn its gain up / unmute it." % mic)
        return
    await set_voice(app, "transcribing")
    lang = app["settings"].get("assistant", "language")
    try:
        text, engine, ms = await modules.owned(app, "assistant", asyncio.get_running_loop().run_in_executor(
            None, v.transcribe, pcm, lang))
    except modules.Stale:
        return                          # Statsy went off while it transcribed: no text, no question; assistant_off
                                        # already set idle, and a newer recording keeps its state
    except Exception as e:
        print("voice:", e)
        code = v.code or "engine"
        msg = str(e)[:160] if v.code else "Speech engine didn't answer: is OpenWhispr running on the PC? (%s)" % str(e)[:80]
        await set_voice(app, "idle", code=code, error=msg)
        return
    total = round((time.perf_counter() - t0) * 1000)
    print("voice: %d ms (engine %d ms) %r" % (total, ms, text[:60]))
    await set_voice(app, "idle")
    await publish(app, {"type": "voice_text", "text": text, "ms": total, "engine_ms": ms, "engine": engine,
                        "audio_s": round(len(pcm) / float(voice.RATE), 1), "at": time.time()})
    if text:
        modules.spawn(app, "assistant", handle_ask(app, None, text, spoken=True, speak=True))


async def handle_voice(app, ws, op):
    v = app["voice"]
    if op == "start":
        if app["talk"].get("conv"):
            await ws.send_json({"type": "voice_state", "state": v.state, "at": time.time(),
                                "error": "A voice conversation is running: stop it first"})
            return
        err = v.start()
        if err:
            print("voice:", err)
            await ws.send_json({"type": "voice_state", "state": v.state, "error": err, "code": v.code,
                                "at": time.time()})
            return
        app["talk"]["voice_owner"] = ws
        await set_voice(app, "listening")
        modules.spawn(app, "assistant", voice_meter(app))
    elif op == "stop":
        await voice_stop(app)
    elif op == "cancel" and v.state == "listening" and not v.continuous:
        v.cancel()
        await set_voice(app, "idle")


# ---------- conversation mode: the PC mic listens, VAD cuts utterances, the deck answers aloud ----------
async def conv_publish(app, phase, **extra):
    c = app["talk"].get("conv") or {}
    await publish(app, dict({"type": "conv", "on": phase != "off", "phase": phase, "at": time.time(),
                             "turns": c.get("turns", 0)}, **extra))


async def conv_start(app, ws):
    v = app["voice"]
    if app["talk"].get("conv"):
        await conv_publish(app, app["talk"]["conv"]["phase"])
        return
    if v.state != "idle":
        await ws.send_json({"type": "conv", "on": False, "phase": "off", "at": time.time(),
                            "error": "The mic is busy: let go of hold-to-talk first"})
        return
    err = v.start(continuous=True)
    if err:
        print("conversation:", err)
        await ws.send_json({"type": "conv", "on": False, "phase": "off", "error": err, "code": v.code,
                            "at": time.time()})
        return
    app["talk"]["voice_owner"] = ws
    app["talk"]["conv"] = {"ws": ws, "phase": "listening", "turns": 0, "started": time.time()}
    app["talk"]["conv"]["task"] = modules.spawn(app, "assistant", conv_loop(app, ws))
    print("conversation: on")


async def conv_phase(app, phase, **extra):
    if app["talk"].get("conv"):
        app["talk"]["conv"]["phase"] = phase
    await conv_publish(app, phase, **extra)


async def conv_loop(app, ws):
    v, loop = app["voice"], asyncio.get_running_loop()
    idle = app["settings"].get("voice", "idle_minutes") * 60
    lang = app["settings"].get("assistant", "language")
    reason, error = "stopped", None
    await conv_phase(app, "listening")
    try:
        while True:
            if ws.closed:
                reason = "disconnected"
                break
            u = v.next_utterance()
            if u is None:
                if time.monotonic() - v.heard > idle:
                    reason = "idle"
                    break
                await broadcast(app, '{"type":"voice_level","level":%.3f,"conv":true}' % v.level)
                await asyncio.sleep(0.08)
                continue
            v.pause()
            await conv_phase(app, "transcribing")
            try:
                text, engine, ms = await modules.owned(app, "assistant",
                                                       loop.run_in_executor(None, v.transcribe, u, lang))
            except Exception as e:
                print("conversation: speech engine:", e)
                reason, error = "error", (str(e)[:160] if v.code else
                                          "Speech engine didn't answer: is OpenWhispr running on the PC?")
                break
            print("conversation: heard %.1f s in %d ms %r" % (len(u) / float(voice.RATE), ms, text[:60]))
            if not text:  # noise, a cough, "thank you" hallucination: ignore and keep listening
                v.resume()
                await conv_phase(app, "listening")
                continue
            app["talk"]["conv"]["turns"] += 1
            await conv_phase(app, "thinking", heard=text[:300])
            entry = await handle_ask(app, ws, text, spoken=True, pc_mic=True)     # the PC's own mic: "pc"
            if entry.get("text") and not entry.get("error"):
                await conv_phase(app, "speaking", reply=entry["text"][:600])
                r = await speak_reply(app, entry["text"], ws, force=True)  # a conversation always talks back
                await wait_spoken(app, r)
                if r["where"] == "pc":
                    await asyncio.sleep(0.3)  # let the room's echo die down before listening again
            elif entry.get("error") and entry["error"] != "stopped":
                await conv_phase(app, "listening", error=entry["error"])
            v.resume()
            await conv_phase(app, "listening")
    except (asyncio.CancelledError, modules.Stale):     # stopped, or Statsy turned off
        reason = "stopped"
    finally:
        v.cancel()
        app["tts"].stop_pc()
        turns = (app["talk"].get("conv") or {}).get("turns", 0)
        app["talk"]["conv"] = None
        print("conversation: off (%s, %d turns)" % (reason, turns))
        extra = {"reason": reason}
        if error:
            extra["error"] = error
        await conv_publish(app, "off", **extra)


async def conv_stop(app):
    c = app["talk"].get("conv")
    if not c:
        await conv_publish(app, "off", reason="stopped")
        return
    app["assistant"].cancel()
    app["tts"].stop_pc()
    c["task"].cancel()


async def conv_interrupt(app):
    """Tap on the orb: stop talking (or thinking) and listen again."""
    c = app["talk"].get("conv")
    if not c:
        app["tts"].stop_pc()  # hold-to-talk reply on the PC speakers
        return
    if c["phase"] == "speaking":
        app["tts"].stop_pc()
        for ev in app["talk"]["evs"].values():
            ev.set()
    elif c["phase"] == "thinking":
        app["assistant"].cancel()


async def handle_conv(app, ws, msg):
    op = msg.get("op")
    if op == "start":
        await conv_start(app, ws)
    elif op == "stop":
        await conv_stop(app)
    elif op == "interrupt":
        await conv_interrupt(app)
    elif op == "spoken":  # the iPad finished (or couldn't) play the clip
        ev = app["talk"]["evs"].get(msg.get("id")) if isinstance(msg.get("id"), str) else None
        if ev is not None:
            ev.set()
    elif op == "test":  # Settings > Test spoken replies
        name = app["settings"].get("name") or ""
        modules.spawn(app, "assistant", speak_reply(
            app, "Hi%s. This is how my replies will sound." % (" " + name if name else ""), ws, force=True))


def mic_list(refresh=False):
    """Microphones Windows has active now (re-read when asked, so a newly plugged mic shows up)."""
    if refresh and voice.AVAILABLE:
        try:
            voice.sd._terminate()
            voice.sd._initialize()
        except Exception:
            pass
    return {"type": "mics", "items": [n for n, _ in voice.inputs()], "default": voice.default_input(),
            "privacy": voice.mic_privacy()}


async def handle_chart(app, ws, msg):
    sym, rng = msg.get("symbol"), msg.get("range")
    allowed = [m["symbol"] for m in app["settings"].get("markets")]
    if sym not in allowed or rng not in feeds.RANGES:
        await ws.send_json({"type": "chart", "symbol": sym, "range": rng, "error": "unknown symbol or range"})
        return
    key, now = (sym, rng), time.time()
    hit = app["charts"].get(key)
    if not hit or now - hit[0] > (120 if rng in ("1D", "5D") else 1800):
        try:
            data = await modules.owned(app, "markets", asyncio.get_running_loop().run_in_executor(
                None, feeds.markets_provider(app["cfg"]).chart, sym, rng))
            hit = app["charts"][key] = (now, data)
        except modules.Stale:           # Markets went off meanwhile: drop the chart or its error (the worker thread
            return                      # finishes on its own; nothing is kept or sent)
        except Exception as e:
            print("chart %s %s: %s" % (sym, rng, str(e)[:120]))
            await ws.send_json({"type": "chart", "symbol": sym, "range": rng, "error": "Couldn't load the chart"})
            return
    await ws.send_json(dict(hit[1], type="chart", symbol=sym))


async def handle_geocode(app, ws, msg):
    q = msg.get("q")
    if not isinstance(q, str) or not 2 <= len(q.strip()) <= 60:
        return
    try:
        res = await asyncio.get_running_loop().run_in_executor(None, feeds.geocode, q.strip())
        await ws.send_json({"type": "geocode", "q": q, "results": res})
    except Exception:
        await ws.send_json({"type": "geocode", "q": q, "results": [], "error": "Place search failed"})


def start_geocode(app, ws, msg):
    """The weather place search in Settings: a setup request, not module work (weather is always on)."""
    asyncio.ensure_future(handle_geocode(app, ws, msg))


async def handle_settings(app, ws, msg):
    st = app["settings"]
    patch = msg.get("patch")
    mic = patch.get("voice", {}).get("mic") if isinstance(patch, dict) and isinstance(patch.get("voice"), dict) else None
    if mic:  # allowlist: only a name from a fresh list of the PC's microphones
        names = (await asyncio.get_running_loop().run_in_executor(None, mic_list))["items"]
        if mic not in names:
            await ws.send_json({"type": "settings", "value": st.value, "error": "That microphone isn't connected"})
            return
    if msg.get("reset") is True:
        old = st.value
        st.reset()
        changed = [k for k in st.value if st.value[k] != old.get(k)]
    else:
        changed, err = st.apply(msg.get("patch"))
        if err:
            await ws.send_json({"type": "settings", "value": st.value, "error": err})
            return
    await after_settings(app, changed)


async def after_settings(app, changed):
    """Tell every screen and restart what depends on the changed settings (the page's Settings and /setup)."""
    st = app["settings"]
    await publish(app, {"type": "settings", "value": st.value, "changed": changed})
    if "location" in changed:
        restart_job(app, "weather")
    if "markets" in changed:
        restart_job(app, "markets")
    if "usage" in changed:
        await publish_usage(app)
        app["usage_wake"].set()
    if "voice" in changed:
        app["voice"].mic = st.get("voice", "mic") or None
    if "calendar" in changed:
        restart_job(app, "calendar")
    if "remote" in changed:
        set_pointer(app)
        await publish(app, app["remote"].state())


async def handle_media(app, ws, msg):
    """Runs on the media thread; the server loop never waits on Windows media calls."""
    op, ok = msg.get("op"), False
    if op not in ("play_pause", "play", "pause", "next", "prev", "seek") or not app.get("mctl"):
        await ws.send_json({"type": "result", "action": "media", "ok": False, "error": "media control unavailable"})
        return
    pos = msg.get("pos")
    if op == "seek" and not (isinstance(pos, (int, float)) and not isinstance(pos, bool) and 0 <= pos < 864000):
        return
    try:
        ok = await modules.owned(app, "media", app["mctl"].command(op, pos, msg.get("status")))
    except modules.Stale:
        return                          # Media went off meanwhile: no result, no follow-up reads
    except Exception as e:
        print("media %s failed: %s" % (op, str(e)[:120]))
    if ok in ("coalesced", "debounced"):
        return  # merged into a press that is already running; that one reports
    if not ok:
        await ws.send_json({"type": "result", "action": "media", "ok": False, "error": "media control failed"})
    modules.spawn(app, "media", media_refresh(app))


def set_pointer(app):
    r, st = app["remote"], app["settings"]
    r.minutes, r.speed, r.accel = st.get("remote", "minutes"), st.get("remote", "speed"), st.get("remote", "accel")


async def handle_remote(app, ws, msg):
    """Remote page input. remote.py enforces on/off, the timeout, value bounds and rate limits."""
    r, op = app["remote"], msg.get("op")
    err = None
    try:
        if op == "on":
            r.turn_on(ws, app["settings"].get("remote", "minutes"))
            print("remote: on (auto-off after %d min without input)" % r.minutes)
        elif op == "off":
            r.turn_off("switch")
            print("remote: off")
        elif op == "move":
            r.move(msg.get("dx"), msg.get("dy"), msg.get("ms"))
            return
        elif op == "click":
            r.click(msg.get("button"), msg.get("double", False))
        elif op == "scroll":
            r.scroll(msg.get("dy", 0), msg.get("dx", 0))
            return
        elif op == "type":
            await modules.owned(app, "remote", asyncio.get_running_loop().run_in_executor(
                app["pc_pool"], r.type, msg.get("text")))
        elif op != "state":
            raise ValueError("unknown remote op")
    except modules.Stale:
        return                          # Remote went off while it typed: no state push, no error
    except OverflowError:
        now = time.time()
        if now - app["rt"].get("remote_limited", 0) > 2:
            app["rt"]["remote_limited"] = now
            await ws.send_json({"type": "result", "action": "remote", "ok": False, "error": "Slow down: too much input"})
        return
    except PermissionError as e:
        err = str(e)
    except ValueError as e:
        err = str(e)
    except OSError as e:
        err = str(e)[:120]
    if op in ("on", "off", "state") or err:
        await publish(app, r.state())
    if err:
        if "Accessibility" in err:                       # the screen shows how to allow it (not the OS's own words)
            err = macros.REASON_ACCESS
        await ws.send_json({"type": "result", "action": "remote", "ok": False, "error": err})


async def handle_update(app, ws, msg):
    """A screen with admin: {"type": "update", "op": "check"}, {"op": "install"} or {"op": "auto", "auto": bool}
    (statspad/updates.py). Install always checks again and verifies the signature and the download before anything
    runs; "auto" only relays the switch to the tray app, which saves it."""
    op = msg.get("op")
    try:
        if op not in ("check", "install", "auto"):
            err = "op must be check, install or auto"
        elif op == "auto" and not isinstance(msg.get("auto"), bool):
            err = "auto must be true or false"
        elif app.get("demo"):
            err = "The demo doesn't update"
        elif op == "auto":
            err = await updates.run_set_auto(app, msg["auto"])
        elif op == "check":
            await updates.run_check(app)
            err = app["updates"].error
        else:
            err = await updates.start_install(app)
    except modules.Stale:                   # Updates went off meanwhile: no answer
        return
    await ws.send_json({"type": "result", "action": "update", "ok": err is None, "error": err})


async def handle(app, ws, msg):
    """Every message is checked against the sending screen's permissions (read live, so a change or a revoke
    applies to the very next message)."""
    t = msg.get("type")
    if access.module_off(app, ws):              # an AI client after "AI clients (MCP)" went off: nothing, and close
        await ws.send_json({"type": "result", "action": msg.get("action") if t is None else t, "ok": False,
                            "error": "module off"})
        await ws.close(code=4403)
        return
    if not access.known(t):                     # default deny: unlisted types, and "auth" after sign-in
        await ws.send_json({"type": "result", "action": t if isinstance(t, str) else None, "ok": False,
                            "error": "unknown message"})
        return
    need = access.MSG_PERM[t]
    if not access.allows(app, ws, need):
        await ws.send_json({"type": "result", "action": msg.get("action") if need == "macros" else t, "ok": False,
                            "error": "not allowed", "need": need})
        return
    if not modules.message_on(app, t):         # its module is off on the PC (or can't run here)
        await ws.send_json({"type": "result", "action": msg.get("action") if t is None else t, "ok": False,
                            "error": "module off"})
        return
    if t == "ping":  # echoes the page's own timestamp so it can measure the round trip
        pt = msg.get("t")
        await ws.send_json({"type": "pong", "t": pt if isinstance(pt, (int, float)) and not isinstance(pt, bool) else None,
                            "server": time.time()})
        return
    if t == "todo":
        ok, err = app["todo"].apply(msg, access.sender(app, ws))
        if ok:
            await publish(app, app["todo"].view())
        else:
            await ws.send_json({"type": "result", "action": "todo", "ok": False, "error": err})
    elif t == "media":
        modules.spawn(app, "media", handle_media(app, ws, msg))
    elif t == "ask":
        text = msg.get("text")
        if isinstance(text, str) and text.strip():
            modules.spawn(app, "assistant", handle_ask(app, ws, text))
    elif t == "voice":
        await handle_voice(app, ws, msg.get("op"))
    elif t == "conv":
        await handle_conv(app, ws, msg)
    elif t == "remote":
        await handle_remote(app, ws, msg)
    elif t == "mics":
        # re-reading the devices (PortAudio terminate/initialize) would cut a stream that is open
        refresh = app["voice"].state == "idle" and app["tts"]._playing is None
        try:
            await ws.send_json(await modules.owned(
                app, "assistant", asyncio.get_running_loop().run_in_executor(None, mic_list, refresh)))
        except modules.Stale:
            pass
    elif t == "chart":
        modules.spawn(app, "markets", handle_chart(app, ws, msg))
    elif t == "update":
        modules.spawn(app, "updates", handle_update(app, ws, msg))
    elif t == "geocode":
        start_geocode(app, ws, msg)
    elif t == "settings":
        await handle_settings(app, ws, msg)
    elif t == "layout":
        await layout.from_screen(app, ws, msg)
    elif t == "screen_info":
        layout.report(app, (app["sessions"].get(ws) or {}).get("screen"), msg)
    elif t == "handoff":                        # a Safari tab: a nonce for the Home Screen app (pairing.py, 6)
        sess = app["sessions"].get(ws) or {}
        if msg.get("op") == "end":
            app["pairing"].handoff_end(sess.get("screen"))
        else:
            h = app["pairing"].handoff_start(sess.get("screen"), sess.get("ip"))
            await ws.send_json(dict(h, type="handoff") if h else {"type": "result", "action": "handoff", "ok": False,
                                                                  "error": "not available"})
    elif t == "usage_refresh":
        if time.time() - app["rt"].get("usage_refreshed", 0) < 60:
            await ws.send_json({"type": "result", "action": "usage_refresh", "ok": False,
                                "error": "Refreshed less than a minute ago"})
        else:
            app["rt"]["usage_refreshed"], app["rt"]["usage_force"] = time.time(), True
            await publish_usage(app)
            app["usage_wake"].set()
    elif t in PC_TYPES:
        modules.spawn(app, PC_MODULE[t], handle_pc(app, ws, t, msg))
    elif t == "chat_clear":
        app["assistant"].history = []
        await broadcast(app, json.dumps({"type": "chat_history", "items": []}))
    elif t is None and access.allows(app, ws, "macros"):           # a button press: {"action": id}, no type
        sid = app["sessions"][ws]["screen"]
        if app.get("demo"):
            ok, err = demo_action(app["actions"], msg)
        else:                                  # off the event loop: a macro may wait between its steps
            ok, err = await asyncio.get_running_loop().run_in_executor(None, do_action, app["actions"], msg, sid)
        aid = msg.get("action")
        print("action %s -> %s" % (aid, "ok" if ok else err))
        await ws.send_json({"type": "result", "action": aid if isinstance(aid, str) else None, "ok": ok, "error": err})
    else:
        await ws.send_json({"type": "result", "action": t, "ok": False, "error": "unknown message"})


def hello(app):
    asst, st, v = app["assistant"], app["settings"], app["voice"]
    route = statsy_route(app)
    hide = modules.hidden(app)                  # pages and tiles of modules that are off: the screen hides them
    return {"type": "hello", "host": app["pairing"].device["name"], "pages": st.get("pages"),
            "modules": modules.status(app), "hidden": hide,
            "buttons": [{k: a[k] for k in ("id", "label", "group", "icon")} for a in app["actions"].values()],
            "settings": st.value,
            "options": {"accents": list(settings.ACCENTS), "efforts": list(settings.EFFORTS),
                        "models": list(settings.MODELS), "languages": list(settings.LANGS),
                        "engines": list(settings.ENGINES), "codex_models": list(settings.CODEX_MODELS),
                        "codex_efforts": list(settings.CODEX_EFFORTS), "outs": list(settings.OUTS),
                        "ranges": list(feeds.RANGES),
                        "all_pages": [p for p in settings.PAGES if p not in hide["pages"]],
                        "tiles": {k: list(dict.fromkeys(settings.tile(k, z)["size"] for z in v))   # pages before cells
                                  for k, v in settings.TILES.items() if k not in hide["tiles"]},
                        "cells": {k: settings.sizes(k) for k in settings.TILES if k not in hide["tiles"]},
                        "home_default": [settings.tile(i, z) for i, z in settings.HOME if i not in hide["tiles"]]},
            "pc": {"audio": bool(app.get("audio")), "windows": bool(app.get("wins")),
                   "clipboard": bool(app.get("clip"))},
            "voice": {"status": v.status(), "state": v.state, "engine": v.engine},
            "tts": app["tts"].status(),
            "server": {"started": app["rt"].get("started"), "boot": psutil.boot_time(), "now": time.time()},
            "assistant": {"status": statsy_problem(app, route), "model": st.get("assistant", "model"),
                          "codex": asst.status("codex"), "provider": route["provider"],
                          "label": providers.label(route["engine"], route["model"]),   # "" for the CLI engines
                          "actions": [{"id": i, "label": app["actions"][i]["label"]}
                                      for i in asst.allowed if i in app["actions"]]}}


async def ws_handler(req):
    app = req.app
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=16384, compress=False)
    await ws.prepare(req)
    if not await access.sign_in(app, ws, req):
        return ws
    app["clients"].add(ws)
    try:
        await ws.send_json(hello(app))
        me = app["pairing"].screens.get((app["sessions"].get(ws) or {}).get("screen"))
        if me and app["pairing"].kind(me) == "screen":
            await ws.send_json(layout.message(me))          # its own Home, or follow the default (own: false)
        replay = list(app["state"]["msg"].values()) + [   # all through one gate: permission and module (W4 L1)
            json.dumps(app["todo"].view(), separators=(",", ":"), ensure_ascii=False),
            json.dumps({"type": "chat_history", "items": app["assistant"].history}, separators=(",", ":"),
                       ensure_ascii=False)]
        for text in replay:
            if access.may_receive(app, ws, text):
                await ws.send_str(text)
        async for m in ws:
            if m.type != WSMsgType.TEXT:
                continue
            try:
                msg = json.loads(m.data)
            except ValueError:
                continue
            if isinstance(msg, dict):
                try:
                    await handle(app, ws, msg)
                except modules.Stale:                   # the module went off meanwhile: no reply, as everywhere
                    pass
                except Exception as e:                  # one bad message must not drop the screen's socket
                    print("ws: %s: %s" % (type(e).__name__, str(e)[:160]))
                    await ws.send_json({"type": "result", "ok": False, "error": "That didn't work on the PC"})
            else:
                await ws.send_json({"type": "result", "action": None, "ok": False, "error": "bad message"})
    finally:
        access.end_session(app, ws)
        app["clients"].discard(ws)
        if app["talk"].get("conv") and app["talk"]["conv"]["ws"] is ws:
            await conv_stop(app)
        if app["talk"].get("voice_owner") is ws:
            app["talk"]["voice_owner"] = None
        if app["remote"].owner is ws and app["remote"].turn_off("disconnect"):
            print("remote: off (the iPad that turned it on disconnected)")
            await publish(app, app["remote"].state())
    return ws


async def calendar_changed(app):
    restart_job(app, "calendar")
    if not app["onboard"].calendar_url():
        await publish(app, {"type": "calendar", "set": False, "events": [], "next": None})


async def actions_changed(app):
    """Setup rewrote the buttons in config.json: reload the allowlist and give every screen its new buttons."""
    app["actions"] = load_actions(app["cfg"])
    asst = app["assistant"]
    asst.allowed = [i for i in asst.allowed if i in app["actions"]]
    msg = json.dumps(hello(app), separators=(",", ":"), ensure_ascii=False)
    for ws in list(app["clients"]):
        try:
            await ws.send_str(msg)
        except Exception:
            app["clients"].discard(ws)


async def assistant_changed(app):
    """Setup picked another AI for Statsy: every screen gets the new status and label."""
    msg = json.dumps(hello(app), separators=(",", ":"), ensure_ascii=False)
    for ws in list(app["clients"]):
        try:
            await ws.send_str(msg)
        except Exception:
            app["clients"].discard(ws)


async def modules_changed(app):
    """Setup turned modules on or off and already applied it (hooks["modules_sync"], before any await): tell every
    screen what to show."""
    if "markets" not in app["state"]["msg"]:
        await publish(app, {"type": "markets", "items": [], "updated": time.time(), "off": True})
    msg = json.dumps(hello(app), separators=(",", ":"), ensure_ascii=False)
    for ws in list(app["clients"]):
        try:
            await ws.send_str(msg)
        except Exception:
            app["clients"].discard(ws)


async def no_framing(req, resp):
    """The pages a person types or scans to (/, /p, /setup) can't be put in another site's frame (clickjacking).
    Only framing is limited: no script-src, because setup.html has to run on Safari 9, which can't do hash sources."""
    if req.path in ("/", "/p", "/setup"):
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'")


def make_app(cfg, data_dir=None, secret_store=None, cfg_path=None):
    """cfg_path: where setup may write the macro buttons (main passes the real config file; tests get the temp
    data folder, never the user's config)."""
    data_dir = Path(data_dir or paths.data_dir())
    app = web.Application(client_max_size=64 * 1024)
    app["rt"] = {}  # runtime state changed after start (refresh times)
    app["cfg"], app["actions"] = cfg, load_actions(cfg)
    app["clients"], app["state"] = set(), {"msg": {}}
    app["usage"] = {"claude": None, "claude_note": None, "codex": None}
    app["settings"] = Settings(cfg, data_dir / "settings.json")
    app["voice"] = voice.Voice(cfg)
    app["voice"].mic = app["settings"].get("voice", "mic") or None
    app["battery"] = battery.make() if cfg.get("battery", True) else None
    app["remote"] = remote.make(cfg)
    set_pointer(app)
    app["rt"]["started"] = time.time()
    app["jobs"], app["charts"] = {}, {}
    app["media"] = platform.features().media_backend()
    app["audio"], app["wins"], app["clip"] = pc.make() if cfg.get("pc", True) else (None, None, None)
    app["pc_pool"] = ThreadPoolExecutor(2, thread_name_prefix="pc")
    app["todo"] = Todo(data_dir / "todo.json")
    app["updates"] = updates.Updates(data_dir)
    app["assistant"] = Assistant(cfg, data_dir)
    app["tts"] = tts.TTS(cfg, data_dir)
    app["tts_pool"] = ThreadPoolExecutor(1, thread_name_prefix="tts")
    app["clips"] = {"silence": voice.to_wav(bytes(3200))}  # 0.1 s; played on the first tap to unlock iOS audio
    app["talk"] = {"conv": None, "voice_owner": None, "say_id": None,
                    "evs": {}}  # voice mode state
    known = {a.get("id") for a in cfg.get("actions", []) if isinstance(a, dict)}
    for bad in [i for i in app["assistant"].allowed if i not in known]:
        raise SystemExit("config: assistant.actions has %r, which is not an action id" % bad)
    # an id for another OS's button (a 0.9.0 config moved to a Mac) is not offered to Statsy here; never a crash
    app["assistant"].allowed = [i for i in app["assistant"].allowed if i in app["actions"]]
    access.setup(app, cfg, data_dir, secret_store)
    app.on_response_prepare.append(no_framing)
    app.router.add_get("/", index)
    app.router.add_get("/p", pair_page)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/art", art)
    app.router.add_get("/grid.js", grid_js)
    app.router.add_get("/winicon", winicon)
    app.router.add_get("/tts", tts_clip)
    app.router.add_static("/icons/", paths.web_dir() / "icons", append_version=False)
    app.router.add_get("/manifest.webmanifest", manifest)
    app.router.add_get("/icon.png", icon_file("apple-touch-icon-180.png"))
    app.router.add_get("/favicon.ico", icon_file("favicon.ico"))
    app.router.add_get("/apple-touch-icon.png", icon_file("apple-touch-icon-180.png"))
    app.router.add_get("/apple-touch-icon-precomposed.png", icon_file("apple-touch-icon-180.png"))
    app.router.add_get("/apple-touch-icon-152x152.png", icon_file("apple-touch-icon-152.png"))
    app.router.add_get("/apple-touch-icon-180x180.png", icon_file("apple-touch-icon-180.png"))
    app["hooks"] = {"settings_changed": lambda changed: after_settings(app, changed),
                    "calendar_changed": lambda: calendar_changed(app),
                    "actions_changed": lambda: actions_changed(app),
                    "modules_sync": lambda: sync_modules(app),
                    "modules_changed": lambda: modules_changed(app),
                    "assistant_changed": lambda: assistant_changed(app)}
    onboard.setup(app, data_dir, cfg_path or data_dir / "config.json")
    app_window.setup(app)                                # the PC's own app page, /app
    app.cleanup_ctx.append(start_stats)
    return app


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # sends nothing; picks the LAN interface
        return s.getsockname()[0]
    except OSError:
        return "<pc-ip>"
    finally:
        s.close()


def fresh_config_text(plat=None):
    """The first-run config: the bundled example, with the host OS's own example buttons. The example lists the
    Windows set (it is kept as it is on Windows); on a Mac or Linux box that set would all be hidden (zero buttons)."""
    plat = plat or sys.platform
    text = paths.EXAMPLE_CONFIG.read_text(encoding="utf-8")
    if plat == "win32":
        return text
    cfg = json.loads(text)
    cfg["actions"] = [dict(t) for t in onboard.templates_for(plat)]
    have = {a["id"] for a in cfg["actions"]}
    a = cfg.get("assistant")
    if isinstance(a, dict) and isinstance(a.get("actions"), list):
        safe = {x["id"] for x in cfg["actions"] if not macros.risky(x)}
        a["actions"] = [i for i in a["actions"] if i in have and i in safe]   # risky macros start off for Statsy
    return json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"


def load_config():
    """The config file; on the first run it's created from the bundled example (in the data folder)."""
    cfg_path = paths.config_path()
    if not cfg_path.exists():
        if paths.env("CONFIG"):
            raise SystemExit("%s missing (set by STATSPAD_CONFIG)" % cfg_path)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(fresh_config_text(), encoding="utf-8")
        print("First run: created %s from the example config" % cfg_path)
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            raise ValueError("not a JSON object")
        return cfg
    except ValueError as e:                              # UnicodeDecodeError is one too
        bak = cfg_path.with_name(cfg_path.name + ".bak-macros")        # what onboard.backup_macros keeps
        raise SystemExit("Statspad: %s is damaged (%s)%s" % (
            cfg_path, e, "; an older copy is in %s" % bak if bak.exists() else ""))


def already_running(data):
    """The port of a Statspad that runs from this data folder now (runtime.json names a live process whose /hello
    answers with the same device id): its runtime.json record {"port", "pid", ...}, else None. Starting a second one
    would only fight it for the keys and files."""
    import os
    r = ports.runtime_read(data)
    if r is None or not r["id"] or r["pid"] == os.getpid() or not psutil.pid_exists(r["pid"]):
        return None
    try:     # shortcut: loopback only, so a server bound to one LAN address isn't seen; upgrade if that is ever used
        with net.urlopen_local("http://127.0.0.1:%d/hello" % r["port"], 2) as resp:
            return r if json.loads(resp.read(65536)).get("id") == r["id"] else None
    except (OSError, ValueError, AttributeError):
        return None


def stop_old(r):
    """The tray app started this server, so an older one of the same data folder and device (proved by already_running)
    is its own orphan: stop it, so the port and the files are free."""
    try:
        p = psutil.Process(r["pid"])
        p.terminate()
        try:
            p.wait(10)
        except psutil.TimeoutExpired:
            p.kill()
            p.wait(5)
    except psutil.NoSuchProcess:
        pass
    except (psutil.Error, OSError) as e:
        raise SystemExit("Statspad: the older copy (process %d) wouldn't stop (%s)" % (r["pid"], type(e).__name__))


def listen(cfg, first_run):
    """The listening socket and its port (statspad.ports): the saved port, else a free one, saved for next time.
    STATSPAD_PORT / --port: exactly that port, never saved."""
    over = paths.env("PORT")
    try:
        override = ports.check(over, "STATSPAD_PORT / --port") if over else None
    except ports.BadPort as e:                           # 0, 8765, 70000, "abc": the same rule as --port
        raise SystemExit("Statspad: %s" % e)
    saved = None if first_run else ports.saved_port(cfg)
    try:
        sock, port, note = ports.choose(cfg.get("host", "0.0.0.0"), saved, override)
    except ports.PortTaken as e:
        raise SystemExit("Statspad: %s" % e)
    if note:
        print("Statspad: %s. Paired screens find it there by themselves." % note)
    if override is None and ports.saved_port(cfg) != port:
        before = None if first_run else ports.saved_port(cfg)
        if ports.save(paths.config_path(), port, before):
            print("Saved port %d in %s" % (port, paths.config_path()))
        else:
            print("Note: couldn't save port %d in %s; the next start picks a port again." % (port, paths.config_path()))
        if before:
            cfg["old_ports"] = [before] + [o for o in ports.old_ports(cfg) if o not in (before, port)]
        cfg["port"] = port
    return sock, port


def runtime_attach(app, data, port):
    """While this server listens, runtime.json in the data folder says where (port, PID, device id), so `statspad
    status` and the other commands reach the running server even when it isn't on the saved port (moved, or
    STATSPAD_PORT / --port). Removed again on a clean stop; the CLI checks the PID and the device id anyway."""
    async def on_startup(_app):
        if not ports.runtime_write(data, port, app["pairing"].device["id"], __version__):
            print("Note: couldn't write %s; `statspad status` shows the saved port." % (data / ports.RUNTIME))

    async def on_cleanup(_app):
        ports.runtime_clear(data)

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)


def main():
    shell.take()                                         # the tray link's token: in memory, never in a child's env
    first_run = not paths.config_path().exists()
    cfg = load_config()
    data = paths.data_dir()
    data.mkdir(parents=True, exist_ok=True)
    running = already_running(data)
    if running and not shell.active():                   # before listen(): it must not move or save the port
        raise SystemExit("Statspad is already running (port %d)" % running["port"])
    if running:                                          # under the tray app: the old one is its orphan
        print("stopping the older Statspad (port %d) left running" % running["port"])
        stop_old(running)
    sock, port = listen(cfg, first_run)
    try:
        app = make_app(cfg, data, cfg_path=paths.config_path())
    except pairing.KeychainUnavailable as e:             # never start with fresh keys after a read error
        sock.close()
        raise SystemExit("Statspad: %s" % e)
    app["rt"]["port"] = port
    app["rt"]["port_forced"] = bool(paths.env("PORT"))   # STATSPAD_PORT / --port: chosen on purpose, not moved
    runtime_attach(app, data, port)                      # runtime.json: what `statspad status` reads
    if cfg.get("mdns", True) is not False:
        app.cleanup_ctx.append(discovery.announce)
    print("Statspad on port %d (%d actions)" % (port, len(app["actions"])))
    print("Open on the tablet:  http://%s:%d/  or  http://%s:%d/" % (app["mdns_host"], port, lan_ip(), port))
    ob = app["onboard"]
    if not ob.state.done:
        print("First run: set Statspad up at http://127.0.0.1:%d/setup on this PC, or open the address above on "
              "the tablet." % port)
        if sys.stdout and sys.stdout.isatty():           # never into the background log
            print("Setup code for the tablet: %s (valid %d min; this PC's setup page shows it and can make a new one)"
                  % (ob.current_code(), onboard.CODE_TTL // 60))
            ob.on_new_code = lambda c: print("New setup code for the tablet: %s" % c)
        if onboard.may_open_browser() and not shell.active():   # the tray app opens its own pages
            async def open_setup(app):
                asyncio.get_running_loop().call_later(
                    1.0, lambda: webbrowser.open("http://127.0.0.1:%d/setup" % port))
            app.on_startup.append(open_setup)
    else:
        print("Pair a screen: run `statspad pair` on this PC (%d paired). Change setup: `statspad setup`."
              % len(app["pairing"].screens))
    if app["legacy"]:
        print("Note: an old shared token (config.json \"token\" or .token) is no longer accepted. Pair each screen.")
    if app["secrets_note"]:
        print(app["secrets_note"])
    if app["pairing"].secrets.where != "keychain":
        print("Note: no working keychain. The PC's own keys are in .secrets.json in the data folder (only you can "
              "read it); a calendar link and API keys can't be saved until the keychain works.")
    if cfg.get("allow_public"):
        print("WARNING: allow_public is on. Never forward this port on your router: the page controls this PC.")
    shell.attach(app, port)                              # under the tray app: hello when up, stop when stdin closes
    web.run_app(app, sock=sock, print=None, access_log=None)   # the socket ports.choose bound: no race


if __name__ == "__main__":
    main()
