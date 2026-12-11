# SPDX-License-Identifier: AGPL-3.0-or-later
"""Each screen's own Home layout.

The shared settings "home" list is the default: new screens, and every screen without a layout of its own, follow it.
A screen's own layout lives on its pairing record (pairing.json), so revoking a screen removes it too:

    "layout": {"v": 1, "rev": 7, "land": [tiles], "port": [tiles] or null}     port null: same as land
    "form": "tablet" | "phone",  "bento": {"land": [w, h], "port": [w, h]}      what the screen reported

A tile is {"id", "w", "h", "size"}; settings._home checks every list. Layouts are an order, not coordinates: the
screen packs them first-fit from the top left (web/grid.js), so the same list always packs the same way.

Every save names the revision it started from. A stale one is refused (Stale, a 409 on the API) with the newest
layout, so two editors (the PC's Home layout page and the iPad's own Settings) never overwrite each other unseen. The
default's revision is a checksum of its list, so a change from any path (an older page's Settings) counts too.

Both editors save through save(): the PC app's /app/api/layout (admin, this PC only) and the "layout" WebSocket
message (a screen with admin, for its own layout only). After a save only that screen gets {"type": "layout"}.
"""
import json
import zlib

from . import access, modules, settings

V = 1
FORMS = ("tablet", "phone")
ORIENTS = ("land", "port")
COLS = {"tablet": {"land": 6, "port": 4}, "phone": {"port": 1, "land": 2}}     # what grid.js lays out
MAX_REV = 2 ** 32


class Stale(Exception):
    """Another editor saved first. current: the newest state, as state() or default_state() gives it."""
    def __init__(self, current):
        super().__init__("stale")
        self.current = current


def _rev(v, what="rev"):
    return settings._int(v, 0, MAX_REV, what)


def own(s):
    """A screen record's own layout, checked again on every read (a hand-edited file, or a tile that no longer
    exists): None when it has none, or it no longer passes (the screen then follows the default)."""
    lay = s.get("layout")
    if not isinstance(lay, dict):
        return None
    try:
        return {"v": V, "rev": _rev(lay.get("rev")), "land": settings._home(settings.resize(lay.get("land"))),
                "port": None if lay.get("port") is None else settings._home(settings.resize(lay.get("port")))}
    except ValueError:
        return None


def rev_of(s):
    """A screen's current revision: its layout's, else the last one before a reset, else 0."""
    lay = s.get("layout") if isinstance(s.get("layout"), dict) else {}
    for v in (lay.get("rev"), s.get("layout_rev")):
        if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_REV:
            return v
    return 0


def default_rev(home):
    return zlib.crc32(json.dumps(home, sort_keys=True, separators=(",", ":")).encode())


def default_state(app):
    home = app["settings"].get("home")
    return {"screen": "default", "rev": default_rev(home), "land": home, "port": None}


def state(s):
    """One screen's layout as the editors and the screen get it. own false: it follows the default (land and port
    are then null, and the screen uses settings "home")."""
    lay = own(s)
    return {"screen": s["id"], "own": lay is not None, "rev": rev_of(s),
            "land": lay["land"] if lay else None, "port": lay["port"] if lay else None}


def _screen(app, sid):
    p = app["pairing"]
    s = p.screens.get(sid) if isinstance(sid, str) else None
    if not s or p.kind(s) != "screen":               # an AI client (MCP) has no Home
        raise KeyError("No such screen")
    return s


def message(s):
    """The push a screen gets: {"type": "layout", ...state}."""
    return dict({"type": "layout"}, **state(s))


async def push(app, sid):
    """Send a screen its layout, on every connection it has open now. Returns the screen ids that got it."""
    s = app["pairing"].screens.get(sid)
    if not s:
        return []
    text = json.dumps(message(s), separators=(",", ":"), ensure_ascii=False)
    sent = False
    for ws, info in list(app["sessions"].items()):
        if info.get("screen") != sid or ws not in app["clients"] or not access.may_receive(app, ws, text):
            continue
        try:
            await ws.send_str(text)
            sent = True
        except Exception:
            app["clients"].discard(ws)
    return [sid] if sent else []


def following(app, online):
    """Online screens without a layout of their own (they show the default)."""
    p = app["pairing"]
    return [sid for sid, s in p.screens.items() if sid in online and p.kind(s) == "screen" and own(s) is None]


async def save(app, b, online=()):
    """The one save path for both editors. b: {"screen": id or "default", "land", "port", "rev"} or {"screen",
    "reset": true, "rev" (optional)}. Returns the new state with "delivered" (the screens that were sent it);
    raises Stale, KeyError (no such screen) or ValueError (a bad layout)."""
    if not isinstance(b, dict):
        raise ValueError("Send a JSON object")
    settings._keys(b, ("screen", "land", "port", "rev", "reset"), "layout")
    reset = b.get("reset") is True
    if b.get("reset") not in (None, True, False):
        raise ValueError("reset must be true or false")
    rev = None if b.get("rev") is None else _rev(b.get("rev"))
    if rev is None and not reset:
        raise ValueError("rev is missing: send the revision you started from")
    sid = b.get("screen")
    if sid == "default":
        if b.get("port") is not None:
            raise ValueError("The default has one layout for every form: leave port empty")
        st = app["settings"]
        if rev is not None and rev != default_rev(st.get("home")):
            raise Stale(default_state(app))
        home = [settings.tile(i, z) for i, z in settings.HOME] if reset else settings._home(b.get("land"))
        changed, err = st.apply({"home": home})
        if err:
            raise ValueError(err)
        if changed:
            await app["hooks"]["settings_changed"](changed)     # every screen gets the new settings, as before
        return dict(default_state(app), ok=True, delivered=following(app, set(online)))
    s = _screen(app, sid)
    if rev is not None and rev != rev_of(s):
        raise Stale(state(s))
    if reset:
        app["pairing"].set_layout(sid, None)
    else:
        land = settings._home(b.get("land"))
        port = None if b.get("port") is None else settings._home(b.get("port"))
        if port is not None and s.get("form") == "phone":
            raise ValueError("A phone has one layout: leave port empty")
        app["pairing"].set_layout(sid, {"v": V, "rev": rev_of(s) + 1, "land": land, "port": port})
    return dict(state(s), ok=True, delivered=await push(app, sid))


def body(app, online):
    """GET /app/api/layout: every paired screen (not AI clients) with its form, size, online state and layout; the
    default; the sizes each tile allows; the tiles of modules that are off; the columns per form."""
    p = app["pairing"]
    screens = []
    for pub in p.list():
        s = p.screens[pub["id"]]
        if p.kind(s) != "screen":
            continue
        form = s.get("form") if s.get("form") in FORMS else None
        bento = s.get("bento") if isinstance(s.get("bento"), dict) else {}
        screens.append(dict(state(s), id=s["id"], name=s["name"], form=form, online=s["id"] in online,
                            bento={k: bento[k] for k in ORIENTS if k in bento}))
    return {"screens": screens, "default": default_state(app),
            "sizes": {t: settings.sizes(t) for t in settings.TILES},
            "cells": [[int(n) for n in z.split("x")] for z in settings.CELLS],
            "hidden": sorted(modules.hidden(app)["tiles"]), "cols": COLS}


def report(app, sid, msg):
    """A screen's {"type": "screen_info", "form", "orient", "w", "h"}: kept on its record for the PC's previews.
    Anything malformed is ignored (the PC then uses its own guesses)."""
    p = app["pairing"]
    s = p.screens.get(sid)
    if not s or p.kind(s) != "screen" or msg.get("form") not in FORMS or msg.get("orient") not in ORIENTS:
        return
    try:
        size = [settings._int(msg.get("w"), 1, 8000, "w"), settings._int(msg.get("h"), 0, 8000, "h")]
    except ValueError:
        return
    p.set_form(sid, msg["form"], msg["orient"], size)


async def from_screen(app, ws, msg):
    """The iPad's own Settings editor: the "layout" message, for the screen that sent it only (admin, checked by
    access.MSG_PERM). The answer is the same push every save sends; a refused save gets it with "error"."""
    sid = (app["sessions"].get(ws) or {}).get("screen")
    b = {k: msg[k] for k in ("land", "port", "rev", "reset") if k in msg}
    b["screen"] = sid
    try:
        await save(app, b)
    except Stale as e:
        await ws.send_json(dict({"type": "layout"}, **e.current, error="This screen's Home was changed somewhere "
                                "else while you were editing. This is the newest version.", stale=True))
    except (KeyError, ValueError) as e:
        s = app["pairing"].screens.get(sid)
        await ws.send_json(dict(message(s) if s else {"type": "layout"}, error=str(e).strip("'\"")))


def tile_ids(app):
    """Every tile on any Home: the default's and every screen's own (land and port)."""
    ids = {t["id"] for t in app["settings"].get("home") or []}
    for s in app["pairing"].screens.values():
        lay = own(s)
        if lay:
            ids.update(t["id"] for t in lay["land"] + (lay["port"] or []))
    return ids
