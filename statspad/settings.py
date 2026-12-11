# SPDX-License-Identifier: AGPL-3.0-or-later
"""Statspad settings the iPad may change, stored in settings.json next to todo.json.

config.json gives the defaults; settings.json holds only what was changed on the iPad. Every value is
validated here: anything unknown or malformed is rejected, never stored. Pairing and the action
allowlists are not settings: they stay on the PC and can't be reached from the page.
"""
import copy
import json
import math
import re
from pathlib import Path

from . import modules
from .paths import write_atomic

PAGES = ("home", "system", "media", "assistant", "usage", "weather", "markets", "today", "clock", "remote",
         "settings")
ACCENTS = ("blue", "indigo", "purple", "pink", "orange", "green", "teal", "graphite")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MODELS = ("opus", "sonnet")
ENGINES = ("claude", "codex")                   # Claude Code CLI, or ChatGPT through the Codex CLI
CODEX_MODELS = ("gpt-6.2-sol", "gpt-6.1-terra")  # from `codex debug models`; Astra models are never offered
CODEX_EFFORTS = ("low", "medium", "high")
OUTS = ("ipad", "pc")                           # where spoken replies play
LANGS = ("en",)                                 # v0.1 is English only: speech in, replies, every text
# Home tiles are "WxH" grid cells. A tablet has 6 columns in landscape and 4 upright; a phone 1 or 2. Width 6 means
# the full width: the screen clamps a tile's width to its columns. CELLS is every size the grid knows.
CELLS = ("1x1", "2x1", "1x2", "2x2", "3x2", "4x2", "6x1", "6x2")
NAMED = {"small": "1x1", "medium": "2x1", "large": "2x2"}   # the sizes before cells: old files, pages and modules
# The sizes each tile allows, in the order the editors offer them. The one place to widen a tile: add a cell here.
TILES = {
    "media": ("2x1", "2x2", "3x2", "4x2", "6x1"), "stats": ("1x1", "2x1", "2x2", "3x2", "6x1"),
    "volume": ("1x1", "2x1", "1x2"), "audio": ("1x1", "2x1", "1x2"), "weather": ("1x1", "2x1", "1x2", "2x2", "4x2", "6x1"),
    "talk": ("1x1", "2x1", "1x2"), "lock": ("1x1",), "markets": ("2x1", "1x2", "2x2"), "today": ("2x1", "1x2", "2x2"),
    "windows": ("2x1", "2x2"), "clipboard": ("2x1", "2x2"), "battery": ("1x1", "2x1"),
}   # a size is here only when the tile has a face that reads well at it (web/index.html, TR)
for _m in modules.REGISTRY:                     # tiles a module brings itself (not in the default Home)
    TILES.update({t: tuple(NAMED.get(z, z) for z in zs) for t, zs in _m.tile_sizes.items()})
assert all(set(zs) <= set(CELLS) and zs for zs in TILES.values()), "a tile size that isn't one of CELLS"
HOME = [("media", "2x2"), ("stats", "2x1"), ("volume", "2x1"), ("weather", "1x1"), ("audio", "1x1"),
        ("talk", "1x1"), ("lock", "1x1"), ("markets", "2x1"), ("today", "2x2"), ("windows", "2x1"),
        ("clipboard", "2x1"), ("battery", "2x1")]


def size_name(w, h):
    """The old size name nearest to w x h cells, which is also the face the screen draws: 1x1 small, one row and two
    or more wide medium, two rows or more large. Pages from before cells read it."""
    return "small" if w == 1 and h == 1 else "medium" if h == 1 else "large"


def tile(tid, cell):
    """One Home tile as stored and sent: {"id", "w", "h", "size"} ("size" for pages from before cells)."""
    w, h = (int(n) for n in cell.split("x"))
    return {"id": tid, "w": w, "h": h, "size": size_name(w, h)}


def sizes(tid):
    """A tile's allowed sizes as [w, h] pairs (for the pages)."""
    return [[int(n) for n in z.split("x")] for z in TILES[tid]]
FEATURES = ("clipboard",)
PERF = ("low", "normal")
CAL_DAYS = (7, 14, 30)                          # calendar range in days (feeds.CAL_DAYS)
SPEEDS = (60, 80, 100, 130, 170)                # Remote pointer speed in % (remote.SPEEDS)
SYMBOL = re.compile(r"[A-Za-z0-9.^=-]{1,15}")


def defaults(cfg):
    """Settings as config.json describes them (the starting point before any iPad change)."""
    a = cfg.get("assistant") or {}
    u = cfg.get("usage") if isinstance(cfg.get("usage"), dict) else {}
    c = cfg.get("clock") or {}
    v = cfg.get("voice") or {}
    model = a.get("model", "sonnet")
    pages = []
    for p in cfg.get("pages", PAGES):  # v2.1 had one "glance" page; it is now four
        for q in (("usage", "weather", "markets", "today") if p == "glance" else (p,)):
            if q in PAGES and q not in pages:
                pages.append(q)
    pages = pages or list(PAGES)
    if "system" not in pages and "home" in pages:  # v2.3: Home's old stats detail moved to its own page
        pages.insert(pages.index("home") + 1, "system")
    if "remote" not in pages:  # v2.5: PC trackpad page (it stays inactive until switched on there)
        pages.insert(pages.index("settings") if "settings" in pages else len(pages), "remote")
    if "settings" not in pages:
        pages.append("settings")
    eff = a.get("effort") if isinstance(a.get("effort"), dict) else {}
    loc = cfg.get("location", {"name": "New York", "lat": 40.7128, "lon": -74.006})
    return {
        "theme": "auto", "accent": "blue", "density": "spacious",
        "name": str(cfg.get("name", ""))[:40], "perf": "low",
        "voice": {"mic": "", "captions": False, "idle_minutes": int(v.get("idle_minutes", 2) or 2)},
        "remote": {"minutes": 2, "speed": 100, "accel": True},
        "calendar": {"days": 7},
        "pages": pages,
        "clock": {"style": c.get("style", "analog"), "idle_minutes": int(c.get("idle_minutes", 0) or 0),
                  "seconds": bool(c.get("seconds", True)), "night_warm": True},
        "assistant": {"model": model if model in MODELS else "sonnet",
                      "effort": {"opus": eff.get("opus", "high"), "sonnet": eff.get("sonnet", "medium"),
                                 "codex": eff.get("codex", "low")},
                      "engine": a.get("engine", "claude") if a.get("engine") in ENGINES else "claude",
                      "codex_model": a.get("codex_model") if a.get("codex_model") in CODEX_MODELS else CODEX_MODELS[0],
                      "out": "ipad",
                      "speak": bool(v.get("speak", True)), "language": "en"},
        "usage": {"claude": cfg.get("usage") is not False and u.get("claude", False),   # opt-in: it asks Anthropic
                  "probe_minutes": int(u.get("claude_probe_minutes", 15)),
                  "codex": cfg.get("usage") is not False and u.get("codex", True), "island_codex": True},
        "location": loc,
        "home": [tile(i, z) for i, z in HOME],
        "features": {"clipboard": False},
        "markets": cfg.get("markets", [{"symbol": "NVDA", "label": "NVIDIA"}, {"symbol": "TTWO", "label": "Take-Two"},
                                       {"symbol": "VOO", "label": "S&P 500 ETF"}, {"symbol": "EUR=X", "label": "USD/EUR"}]),
    }


def _choice(v, allowed, what):
    if v not in allowed:
        raise ValueError("%s must be one of %s" % (what, ", ".join(map(str, allowed))))
    return v


def _bool(v, what):
    if not isinstance(v, bool):
        raise ValueError("%s must be true or false" % what)
    return v


def _int(v, lo, hi, what):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi or v != int(v):
        raise ValueError("%s must be a whole number from %d to %d" % (what, lo, hi))
    return int(v)


def _text(v, n, what):
    if not isinstance(v, str) or not v.strip() or len(v) > n or any(ord(ch) < 32 for ch in v):
        raise ValueError("%s must be 1-%d characters" % (what, n))
    return v.strip()


def _keys(d, allowed, what):
    if not isinstance(d, dict):
        raise ValueError("%s must be an object" % what)
    extra = set(d) - set(allowed)
    if extra:
        raise ValueError("unknown setting %s.%s" % (what, sorted(extra)[0]))


def validate_patch(patch):
    """Returns a clean copy of a partial settings object, or raises ValueError with a plain reason."""
    _keys(patch, ("theme", "accent", "density", "pages", "clock", "assistant", "usage", "location", "markets",
                  "home", "features", "name", "perf", "voice", "remote", "calendar"), "settings")
    out = {}
    for k, v in patch.items():
        if k == "theme":
            out[k] = _choice(v, ("auto", "light", "dark"), "theme")
        elif k == "accent":
            out[k] = _choice(v, ACCENTS, "accent")
        elif k == "density":
            out[k] = _choice(v, ("comfortable", "spacious"), "density")
        elif k == "name":
            out[k] = "" if v == "" else _text(v, 40, "name")
        elif k == "perf":
            out[k] = _choice(v, PERF, "performance mode")
        elif k == "voice":
            _keys(v, ("mic", "captions", "idle_minutes"), "voice")
            vo = {}
            if "mic" in v:  # the server also checks the name against the PC's current microphones
                vo["mic"] = "" if v["mic"] == "" else _text(v["mic"], 120, "microphone")
            if "captions" in v:
                vo["captions"] = _bool(v["captions"], "captions")
            if "idle_minutes" in v:
                vo["idle_minutes"] = _int(v["idle_minutes"], 1, 10, "conversation idle minutes")
            out[k] = vo
        elif k == "remote":
            _keys(v, ("minutes", "speed", "accel"), "remote")
            ro = {}
            if "minutes" in v:
                ro["minutes"] = _int(v["minutes"], 1, 10, "remote minutes")
            if "speed" in v:
                ro["speed"] = int(_choice(v["speed"], SPEEDS, "pointer speed"))
            if "accel" in v:
                ro["accel"] = _bool(v["accel"], "pointer acceleration")
            out[k] = ro
        elif k == "calendar":
            _keys(v, ("days",), "calendar")
            if "days" in v:
                out[k] = {"days": int(_choice(v["days"], CAL_DAYS, "calendar range"))}
        elif k == "pages":
            if not isinstance(v, list) or not v or len(v) > len(PAGES) or len(set(v)) != len(v):
                raise ValueError("pages must be a list of distinct page names")
            for p in v:
                _choice(p, PAGES, "page")
            if "settings" not in v:
                raise ValueError("the Settings page can't be hidden")
            out[k] = list(v)
        elif k == "clock":
            _keys(v, ("style", "idle_minutes", "seconds", "night_warm"), "clock")
            c = {}
            for kk, vv in v.items():
                c[kk] = (_choice(vv, ("analog", "digital"), "clock style") if kk == "style" else
                         _int(vv, 0, 240, "idle minutes") if kk == "idle_minutes" else _bool(vv, kk))
            out[k] = c
        elif k == "assistant":
            _keys(v, ("model", "effort", "speak", "language", "engine", "codex_model", "out"), "assistant")
            a = {}
            for kk, vv in v.items():
                if kk == "model":
                    a[kk] = _choice(vv, MODELS, "model")
                elif kk == "effort":
                    _keys(vv, MODELS + ("codex",), "effort")
                    a[kk] = {m: _choice(e, CODEX_EFFORTS if m == "codex" else EFFORTS, "effort") for m, e in vv.items()}
                elif kk == "engine":
                    a[kk] = _choice(vv, ENGINES, "engine")
                elif kk == "codex_model":
                    a[kk] = _choice(vv, CODEX_MODELS, "ChatGPT model")
                elif kk == "out":
                    a[kk] = _choice(vv, OUTS, "spoken reply output")
                elif kk == "speak":
                    a[kk] = _bool(vv, "speak")
                else:
                    a[kk] = _choice(vv, LANGS, "language")
            out[k] = a
        elif k == "usage":
            _keys(v, ("claude", "probe_minutes", "codex", "island_codex"), "usage")
            out[k] = {kk: (_int(vv, 5, 240, "probe minutes") if kk == "probe_minutes" else _bool(vv, kk))
                      for kk, vv in v.items()}
        elif k == "location":
            _keys(v, ("name", "lat", "lon"), "location")
            if set(v) != {"name", "lat", "lon"}:
                raise ValueError("location needs name, lat and lon")
            lat, lon = v["lat"], v["lon"]
            for n, lo, hi in ((lat, -90, 90), (lon, -180, 180)):
                if isinstance(n, bool) or not isinstance(n, (int, float)) or math.isnan(n) or not lo <= n <= hi:
                    raise ValueError("location coordinates are out of range")
            out[k] = {"name": _text(v["name"], 60, "place name"), "lat": round(float(lat), 4), "lon": round(float(lon), 4)}
        elif k == "home":
            out[k] = _home(v)
        elif k == "features":
            _keys(v, FEATURES, "features")
            out[k] = {kk: _bool(vv, kk) for kk, vv in v.items()}
        elif k == "markets":
            if not isinstance(v, list) or len(v) > 8:
                raise ValueError("markets must be a list of at most 8 symbols")
            ms, seen = [], set()
            for m in v:
                _keys(m, ("symbol", "label"), "market")
                sym = m.get("symbol")
                if not isinstance(sym, str) or not SYMBOL.fullmatch(sym):
                    raise ValueError("symbol %r isn't valid" % (sym,))
                sym = sym.upper()
                if sym in seen:
                    raise ValueError("%s is listed twice" % sym)
                seen.add(sym)
                ms.append({"symbol": sym, "label": _text(m.get("label") or sym, 24, "label")})
            out[k] = ms
    return out


def _home(v):
    """A Home layout: an ordered list of visible tiles, each a known id with a size that tile allows. A tile is
    {"id", "w", "h"} in cells ("size" next to them is ignored: it is worked out again), or the older {"id", "size"}
    with small, medium or large, which becomes 1x1, 2x1 or 2x2. Always returns tiles as tile() writes them."""
    if not isinstance(v, list) or len(v) > len(TILES):
        raise ValueError("home must be a list of tiles")
    out, seen = [], set()
    for t in v:
        if isinstance(t, dict) and ("w" in t or "h" in t):
            _keys(t, ("id", "w", "h", "size"), "tile")
            cell = "%dx%d" % (_int(t.get("w"), 1, 6, "tile width"), _int(t.get("h"), 1, 2, "tile height"))
        else:
            _keys(t, ("id", "size"), "tile")
            cell = NAMED.get(t.get("size")) if isinstance(t.get("size"), str) else None
            if cell is None:
                raise ValueError("a tile needs w and h, or a size of small, medium or large")
        tid = t.get("id")
        if not isinstance(tid, str) or tid not in TILES:
            raise ValueError("unknown tile %r" % (tid,))
        if tid in seen:
            raise ValueError("tile %s is listed twice" % tid)
        if cell not in TILES[tid]:
            zs = TILES[tid]
            raise ValueError("%s can be %s" % (tid, zs[0] if len(zs) == 1 else ", ".join(zs[:-1]) + " or " + zs[-1]))
        seen.add(tid)
        out.append(tile(tid, cell))
    return out


def migrate(saved):
    """Older settings.json files: the PC screen tile became the device battery tile in v2.5; a voice language other
    than English (Statspad 0.1 is English only) becomes English, so the rest of the file still loads."""
    if not isinstance(saved, dict):
        return saved
    f = saved.get("features")
    if isinstance(f, dict):
        f.pop("screen", None)
    a = saved.get("assistant")
    if isinstance(a, dict) and "language" in a and a["language"] not in LANGS:
        a["language"] = LANGS[0]              # an earlier voice language (auto, sq, de): English only now
    home = saved.get("home")
    if isinstance(home, list):
        for t in home:
            if isinstance(t, dict) and t.get("id") == "screen":
                t["id"] = "battery"
                if not isinstance(t.get("size"), str) or NAMED.get(t["size"]) not in TILES["battery"]:
                    t["size"] = "medium"
        resize(home)
    return saved


def nearest(tid, w, h):
    """The allowed size of tid nearest to w x h cells (fewest cells off, then the larger): where a size a tile no
    longer allows goes."""
    return min(TILES[tid], key=lambda z: (abs(int(z[0]) - w) + abs(int(z[2]) - h), -int(z[0]) * int(z[2])))


def resize(home):
    """A saved Home list, in place: a known tile at a size it no longer allows (Today 4x2, dropped in 0.1: a short
    list left most of it empty) moves to the nearest size it allows, so the layout still loads. Anything else is
    left for _home to check."""
    if not isinstance(home, list):
        return home
    for t in home:
        if not (isinstance(t, dict) and isinstance(t.get("id"), str) and t["id"] in TILES and "w" in t and "h" in t):
            continue
        w, h = t.get("w"), t.get("h")
        if not all(isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 6 for n in (w, h)):
            continue
        if "%dx%d" % (w, h) not in TILES[t["id"]]:
            t.update(tile(t["id"], nearest(t["id"], w, h)))
    return home


def merge(base, patch):
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k != "location":
            out[k] = merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class Settings:
    def __init__(self, cfg, path):
        self.path = Path(path)
        self.base = defaults(cfg)
        self.saved = {}
        if self.path.exists():
            try:
                raw = migrate(json.loads(self.path.read_text(encoding="utf-8")))
                if not isinstance(raw, dict):
                    raise ValueError("not an object")
                for k, v in raw.items():          # one bad value drops only its own setting
                    try:
                        self.saved.update(validate_patch({k: v}))
                    except ValueError as e:
                        print("settings.json: %r ignored (%s)" % (k, e))
            except (ValueError, OSError) as e:
                print("settings.json ignored (%s); using config.json defaults" % e)
                self.saved = {}
        self.value = merge(self.base, self.saved)

    def apply(self, patch):
        """Validate, merge, save. Returns (changed top-level keys, None) or (None, error)."""
        try:
            clean = validate_patch(patch)
        except ValueError as e:
            return None, str(e)
        new_saved = merge(self.saved, clean)
        new_value = merge(self.base, new_saved)
        changed = [k for k in clean if new_value.get(k) != self.value.get(k)]
        self.saved, self.value = new_saved, new_value
        write_atomic(self.path, json.dumps(self.saved, indent=2, ensure_ascii=False))
        return changed, None

    def reset(self):
        self.saved, self.value = {}, copy.deepcopy(self.base)
        if self.path.exists():
            self.path.unlink()

    def get(self, *keys):
        v = self.value
        for k in keys:
            v = v[k]
        return v
