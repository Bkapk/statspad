# SPDX-License-Identifier: AGPL-3.0-or-later
"""Home layouts per screen (statspad/layout.py): tiles in cells (w x h) and the older small/medium/large, the
screen record's own layout, revisions and the 409, reset, the push to that screen only, the iPad's own editor over
the WebSocket, what a screen reports about itself, the assistant's tile union, and pages from before cells still
getting "size"."""
import asyncio
import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from statspad import layout, pairing, server, settings
from tests.helpers import WINDOWS_FEATURES, pair, signed_in
from tests.test_app_window import PageApi
from tests.test_setup import H, LAN

API = "/app/api/layout"


def cells(*pairs):
    return [{"id": i, "w": w, "h": h} for i, w, h in pairs]


class Tiles(unittest.TestCase):
    def test_the_size_table(self):
        self.assertEqual(settings.CELLS, ("1x1", "2x1", "1x2", "2x2", "3x2", "4x2", "6x1", "6x2"))
        for tid, zs in settings.TILES.items():
            self.assertTrue(zs and set(zs) <= set(settings.CELLS), tid)
        self.assertEqual(settings.TILES["lock"], ("1x1",))
        self.assertEqual(settings.TILES["uptime"], ("1x1", "2x1"))     # a module's own sizes
        self.assertEqual(settings.TILES["windows"], ("2x1", "2x2"))    # no 4x2: it reads half empty
        self.assertEqual(settings.TILES["battery"], ("1x1", "2x1"))
        for tid, z in settings.HOME:
            self.assertIn(z, settings.TILES[tid])
        self.assertEqual(settings.sizes("media"), [[2, 1], [2, 2], [3, 2], [4, 2], [6, 1]])

    def test_size_names_for_older_pages(self):
        want = {(1, 1): "small", (2, 1): "medium", (6, 1): "medium", (1, 2): "large", (2, 2): "large",
                (3, 2): "large", (4, 2): "large", (6, 2): "large"}
        for (w, h), name in want.items():
            self.assertEqual(settings.size_name(w, h), name, (w, h))
        self.assertEqual(settings.tile("media", "2x2"), {"id": "media", "w": 2, "h": 2, "size": "large"})

    def test_cells_and_older_sizes_validate(self):
        got = settings._home([{"id": "media", "w": 2, "h": 2}, {"id": "stats", "size": "small"},
                              {"id": "lock", "w": 1, "h": 1, "size": "large"}])      # "size" next to w, h: ignored
        self.assertEqual(got, [{"id": "media", "w": 2, "h": 2, "size": "large"},
                               {"id": "stats", "w": 1, "h": 1, "size": "small"},
                               {"id": "lock", "w": 1, "h": 1, "size": "small"}])
        self.assertEqual(settings._home(got), got)                                  # what it writes reads back

    def test_bad_tiles_are_refused(self):
        bad = [[{"id": "lock", "w": 2, "h": 2}],             # not a size lock allows
               [{"id": "media", "w": 5, "h": 1}],            # not a cell at all
               [{"id": "markets", "w": 4, "h": 2}], [{"id": "battery", "w": 1, "h": 2}],   # cut in round 2
               [{"id": "media", "w": 2, "h": 3}], [{"id": "media", "w": 0, "h": 1}], [{"id": "media", "w": 7, "h": 1}],
               [{"id": "media", "w": 2}], [{"id": "media", "h": 2}], [{"id": "media", "w": True, "h": 1}],
               [{"id": "media", "w": "2", "h": "2"}], [{"id": "media", "w": 1.5, "h": 1}],
               [{"id": "media", "w": 2, "h": 2, "x": 0}], [{"id": "media"}], [{"id": "media", "size": "huge"}],
               [{"id": "media", "size": ["large"]}], [{"id": "shell", "w": 1, "h": 1}], [{"id": ["media"], "w": 2, "h": 2}],
               cells(("media", 2, 2), ("media", 2, 1)), [["media", 2, 2]], "media", None]
        for v in bad:
            with self.assertRaises(ValueError, msg=v):
                settings._home(v)

    def test_old_settings_files_still_load(self):
        d = tempfile.mkdtemp()
        f = Path(d) / "settings.json"
        f.write_text(json.dumps({"home": [{"id": "today", "size": "large"}, {"id": "screen", "size": "large"}]}),
                     encoding="utf-8")
        s = settings.Settings({}, f)
        self.assertEqual(s.get("home"), [{"id": "today", "w": 2, "h": 2, "size": "large"},
                                         {"id": "battery", "w": 2, "h": 1, "size": "medium"}])


class Record(unittest.TestCase):
    def test_own_layout_is_checked_on_every_read(self):
        s = {"id": "s1", "layout": {"v": 1, "rev": 3, "land": [{"id": "media", "size": "large"}], "port": None}}
        self.assertEqual(layout.own(s), {"v": 1, "rev": 3, "land": [{"id": "media", "w": 2, "h": 2, "size": "large"}],
                                         "port": None})                         # an older list: converted on read
        self.assertEqual(layout.state(s)["own"], True)
        for broken in ({"rev": 3, "land": [{"id": "gone", "w": 1, "h": 1}]}, {"rev": "3", "land": []},
                       {"rev": 1, "land": "media"}, "x"):
            s["layout"] = broken
            self.assertIsNone(layout.own(s), broken)                            # then it follows the default
            self.assertFalse(layout.state(s)["own"])
        self.assertEqual(layout.rev_of({"layout_rev": 4}), 4)
        self.assertEqual(layout.rev_of({}), 0)

    def test_malformed_saved_tiles_fall_back_and_never_crash(self):
        """A saved tile with an array, object, null or number id or size (a hand-edited file) must not stop
        Statspad loading: settings.json falls back to the defaults, a screen's own layout to the shared one."""
        bad = ([], {}, None, 1, 1.5, True, "x", ["media"], {"a": 1}, -1, 99)
        bases = ({"id": "media", "w": 2, "h": 2}, {"id": "media", "size": "large"}, {"id": "screen", "size": "large"},
                 {"id": "today", "w": 4, "h": 2})
        d = Path(tempfile.mkdtemp())
        cases = [[dict(b, **{k: v})] for k in ("id", "size", "w", "h") for v in bad for b in bases]
        cases += [x for x in ([1], {"a": 1}, None, "x", 5, [[1]], [None], [["media"]])]
        for home in cases:
            f = d / "settings.json"
            f.write_text(json.dumps({"home": home}), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                s = settings.Settings({}, f)                        # builds, whatever the tile holds
            settings._home(s.get("home"))                           # and what it keeps is a valid Home
            lay = layout.own({"id": "s1", "layout": {"v": 1, "rev": 2, "land": copy.deepcopy(home), "port": copy.deepcopy(home)}})
            if lay is not None:
                settings._home(lay["land"])
        home = [{"id": ["media"], "w": 2, "h": 2}]                  # an array id: the defaults
        f.write_text(json.dumps({"home": home}), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(settings.Settings({}, f).get("home"), settings.defaults({})["home"])
        self.assertIsNone(layout.own({"id": "s1", "layout": {"rev": 2, "land": home, "port": None}}))
        f.write_text(json.dumps({"home": [{"id": "screen", "size": ["large"]}]}), encoding="utf-8")
        self.assertEqual(settings.Settings({}, f).get("home"),                  # the old PC screen tile: battery 2x1
                         [{"id": "battery", "w": 2, "h": 1, "size": "medium"}])

    def test_a_dropped_size_moves_to_the_nearest_allowed(self):
        """Today 4x2 was dropped in 0.1 (a short list left most of it empty): saved layouts that use it still load."""
        self.assertNotIn("4x2", settings.TILES["today"])
        old = [{"id": "today", "w": 4, "h": 2, "size": "large"}, {"id": "media", "w": 4, "h": 2, "size": "large"}]
        s = {"id": "s1", "layout": {"v": 1, "rev": 5, "land": [dict(t) for t in old], "port": [dict(old[0])]}}
        lay = layout.own(s)
        self.assertEqual(lay["land"], [{"id": "today", "w": 2, "h": 2, "size": "large"}, old[1]])
        self.assertEqual(lay["port"], [{"id": "today", "w": 2, "h": 2, "size": "large"}])
        self.assertEqual(lay["rev"], 5)
        saved = settings.migrate({"home": [dict(t) for t in old]})                  # the shared default too
        self.assertEqual(settings._home(saved["home"])[0], {"id": "today", "w": 2, "h": 2, "size": "large"})
        with self.assertRaises(ValueError):                                         # a new save at 4x2 is refused
            settings._home([{"id": "today", "w": 4, "h": 2}])
        for tid in settings.TILES:                                                  # every tile has a nearest size
            for z in settings.CELLS:
                self.assertIn(settings.nearest(tid, int(z[0]), int(z[2])), settings.TILES[tid])

    def test_layout_and_form_survive_a_restart(self):
        d = tempfile.mkdtemp()
        p = pairing.Pairing(d, secret_store=MemStore())
        _key, scr = p.add_screen("Kitchen iPad")
        sid = scr["id"]
        lay = {"v": 1, "rev": 1, "land": settings._home(cells(("media", 2, 2))), "port": None}
        p.set_layout(sid, lay)
        p.set_form(sid, "tablet", "land", [1180, 700])
        p.set_form(sid, "tablet", "port", [820, 1000])
        q = pairing.Pairing(d, secret_store=MemStore())
        self.assertEqual(q.screens[sid]["layout"], lay)
        self.assertEqual(q.screens[sid]["bento"], {"land": [1180, 700], "port": [820, 1000]})
        q.set_form(sid, "phone", "port", [358, 776])                        # another form: older sizes go
        self.assertEqual(q.screens[sid]["bento"], {"port": [358, 776]})
        q.set_layout(sid, None)
        self.assertNotIn("layout", q.screens[sid])
        self.assertEqual(layout.rev_of(q.screens[sid]), 2)                  # a reset moves on, never reuses one
        q.revoke(sid)
        self.assertNotIn(sid, pairing.Pairing(d, secret_store=MemStore()).screens)   # gone with the screen


class MemStore:
    """A keychain stand-in for Pairing (the pepper only)."""
    data = {}

    def get(self, name):
        return self.data.setdefault(name, "ab" * 32)


class Api(PageApi):
    async def get(self, headers=None, status=200):
        r = await self.c.get(API, headers=headers)
        self.assertEqual(r.status, status, await r.text())
        return await r.json()

    async def until(self, ws, typ, cond=lambda m: True):
        for _ in range(80):
            m = await ws.receive_json(timeout=5)
            if m["type"] == typ and cond(m):
                return m
        raise AssertionError("no " + typ)

    async def nothing_of(self, ws, typ):
        """No message of this type before a marker the test pushes to everyone (the server sends in order)."""
        await server.broadcast(self.app, json.dumps({"type": "stats", "mark": 1}))
        while True:
            m = await ws.receive_json(timeout=5)
            self.assertNotEqual(m["type"], typ, m)
            if m.get("mark"):
                return

    async def test_get_lists_screens_the_default_and_sizes(self):
        _k, a = pair(self.app, ["view", "admin"], name="Kitchen iPad")
        self.app["pairing"].add_screen("Claude", perms=["view"], kind="mcp")   # an AI client has no Home
        b = await self.get()
        self.assertEqual([s["name"] for s in b["screens"]], ["Kitchen iPad"])
        s = b["screens"][0]
        self.assertEqual((s["id"], s["own"], s["rev"], s["land"], s["form"], s["online"], s["bento"]),
                         (a, False, 0, None, None, False, {}))
        home = self.app["settings"].get("home")
        self.assertEqual(b["default"], {"screen": "default", "rev": layout.default_rev(home), "land": home, "port": None})
        self.assertEqual(b["sizes"]["lock"], [[1, 1]])
        self.assertEqual(b["cells"][-1], [6, 2])
        self.assertEqual(b["cols"]["tablet"], {"land": 6, "port": 4})
        self.assertIn("uptime", b["hidden"])                                    # its module is off

    async def test_only_this_pc_and_only_with_the_header(self):
        self.assertIn((await self.c.get(API, headers=LAN)).status, (401, 403))
        _k, a = pair(self.app, ["view", "admin"])
        r = await self.c.post(API, json={"screen": a, "land": [], "rev": 0}, headers=dict(H, **LAN))
        self.assertIn(r.status, (401, 403))
        r = await self.c.post(API, json={"screen": a, "land": [], "rev": 0})   # no X-Statspad-Setup
        self.assertIn(r.status, (401, 403))
        self.assertNotIn("layout", self.app["pairing"].screens[a])

    async def test_save_revisions_409_and_reset(self):
        _k, a = pair(self.app, ["view"], name="Hall iPad")
        land = cells(("today", 2, 2), ("lock", 1, 1))
        r = await self.post(API, {"screen": a, "land": land, "port": None, "rev": 0})
        self.assertEqual((r["own"], r["rev"], r["land"][0], r["delivered"]),
                         (True, 1, {"id": "today", "w": 2, "h": 2, "size": "large"}, []))   # offline: nobody got it
        self.assertEqual(json.loads((self.data / "pairing.json").read_text(encoding="utf-8"))["screens"][0]["layout"]["rev"], 1)
        stale = await self.post(API, {"screen": a, "land": cells(("media", 2, 1)), "rev": 0}, status=409)
        self.assertEqual(stale["error"], "stale")
        self.assertEqual((stale["current"]["rev"], stale["current"]["land"][0]["id"]), (1, "today"))   # the newest
        self.assertEqual(layout.own(self.app["pairing"].screens[a])["land"][0]["id"], "today")         # unchanged
        port = cells(("lock", 1, 1), ("today", 2, 1))
        r = await self.post(API, {"screen": a, "land": land, "port": port, "rev": 1})
        self.assertEqual((r["rev"], [t["id"] for t in r["port"]]), (2, ["lock", "today"]))
        await self.post(API, {"screen": a, "reset": True, "rev": 1}, status=409)                     # stale reset
        r = await self.post(API, {"screen": a, "reset": True, "rev": 2})
        self.assertEqual((r["own"], r["rev"], r["land"]), (False, 3, None))                        # a reset moves on
        self.assertNotIn("layout", self.app["pairing"].screens[a])
        for old in (0, 1, 2):                    # a second editor from before the reset, at its exact revision too
            stale = await self.post(API, {"screen": a, "land": cells(("media", 2, 1)), "rev": old}, status=409)
            self.assertEqual((stale["current"]["own"], stale["current"]["rev"]), (False, 3))
        self.assertIsNone(layout.own(self.app["pairing"].screens[a]))                                # still the default
        self.assertEqual((await self.post(API, {"screen": a, "land": land, "rev": 3}))["rev"], 4)
        await self.post(API, {"screen": a, "reset": True})
        self.assertEqual(layout.rev_of(self.app["pairing"].screens[a]), 5)

    async def test_bad_saves(self):
        _k, a = pair(self.app, ["view"])
        for body, status in (({"screen": a, "land": cells(("lock", 2, 2)), "rev": 0}, 400),
                             ({"screen": a, "land": [], "rev": "0"}, 400), ({"screen": a, "land": []}, 400),
                             ({"screen": a, "land": [], "rev": -1}, 400), ({"screen": a, "land": [], "rev": True}, 400),
                             ({"screen": a, "land": [], "rev": 0, "x": 1}, 400),
                             ({"screen": a, "reset": "yes"}, 400),
                             ({"screen": "nope", "land": [], "rev": 0}, 404), ({"land": [], "rev": 0}, 404),
                             ({"screen": "default", "land": [], "port": [], "rev": 0}, 400)):
            r = await self.c.post(API, json=body, headers=H)
            self.assertEqual(r.status, status, body)
        mcp = self.app["pairing"].add_screen("Claude", perms=["view"], kind="mcp")[1]["id"]
        self.assertEqual((await self.c.post(API, json={"screen": mcp, "land": [], "rev": 0}, headers=H)).status, 404)
        self.app["pairing"].set_form(a, "phone", "port", [358, 776])
        r = await self.c.post(API, json={"screen": a, "land": [], "port": [], "rev": 0}, headers=H)
        self.assertEqual(r.status, 400)                                          # a phone has one layout
        self.assertNotIn("layout", self.app["pairing"].screens[a])

    async def test_the_push_goes_to_that_screen_only(self):
        ka, a = pair(self.app, ["view"], name="A")
        kb, b = pair(self.app, ["view"], name="B")
        wa, wa2, wb = (await signed_in(self.c, key=ka), await signed_in(self.c, key=ka), await signed_in(self.c, key=kb))
        for ws in (wa, wa2, wb):
            await self.until(ws, "hello")
            first = await ws.receive_json(timeout=5)                             # right after hello: its own Home
            self.assertEqual((first["type"], first["own"], first["rev"]), ("layout", False, 0))
        r = await self.post(API, {"screen": a, "land": cells(("media", 6, 1)), "rev": 0})
        self.assertEqual(r["delivered"], [a])
        for ws in (wa, wa2):                                                     # every connection of that screen
            m = await self.until(ws, "layout")
            self.assertEqual((m["screen"], m["own"], m["rev"], m["land"]),
                             (a, True, 1, [{"id": "media", "w": 6, "h": 1, "size": "medium"}]))
        await self.nothing_of(wb, "layout")
        self.assertEqual(self.app["settings"].get("home"), settings.defaults({})["home"])   # the default: untouched
        b2 = await self.get()
        self.assertEqual({s["id"]: s["online"] for s in b2["screens"]}, {a: True, b: True})
        for ws in (wa, wa2, wb):
            await ws.close()

    async def test_the_default_reaches_every_screen_and_older_pages_get_size(self):
        k, a = pair(self.app, ["view"])
        ws = await signed_in(self.c, key=k)
        await self.until(ws, "hello")
        rev = (await self.get())["default"]["rev"]
        r = await self.post(API, {"screen": "default", "land": [{"id": "stats", "size": "large"},
                                                                 {"id": "weather", "w": 2, "h": 1}], "rev": rev})
        self.assertEqual(r["delivered"], [a])                                    # follows the default, online
        m = await self.until(ws, "settings")
        self.assertEqual(m["value"]["home"], [{"id": "stats", "w": 2, "h": 2, "size": "large"},
                                              {"id": "weather", "w": 2, "h": 1, "size": "medium"}])
        self.assertEqual(m["changed"], ["home"])
        stale = await self.post(API, {"screen": "default", "land": [], "rev": rev}, status=409)
        self.assertEqual(stale["current"]["rev"], r["rev"])
        self.assertNotEqual(r["rev"], rev)
        # a change from another path (an older page's Settings) moves the default's revision too
        self.app["settings"].apply({"home": [{"id": "lock", "size": "small"}]})
        await self.post(API, {"screen": "default", "land": [], "rev": r["rev"]}, status=409)
        r = await self.post(API, {"screen": "default", "reset": True})
        self.assertEqual(r["land"], [settings.tile(i, z) for i, z in settings.HOME])
        await ws.close()

    @WINDOWS_FEATURES
    async def test_hello_keeps_old_size_names_and_adds_cells(self):
        h = server.hello(self.app)
        self.assertEqual(h["options"]["tiles"]["stats"], ["small", "medium", "large"])
        self.assertEqual(h["options"]["tiles"]["lock"], ["small"])
        self.assertEqual(h["options"]["cells"]["stats"], [[1, 1], [2, 1], [2, 2], [3, 2], [6, 1]])
        self.assertTrue(all("size" in t and "w" in t for t in h["options"]["home_default"]))
        self.assertTrue(all("size" in t for t in h["settings"]["home"]))

    async def test_the_ipads_own_editor_saves_its_own_screen(self):
        k, a = pair(self.app, ["view", "admin"], name="Admin iPad")
        kb, b = pair(self.app, ["view"], name="Other")
        ws, wb = await signed_in(self.c, key=k), await signed_in(self.c, key=kb)
        for w in (ws, wb):
            await self.until(w, "hello")
        await ws.send_json({"type": "layout", "screen": b, "land": cells(("lock", 1, 1)), "rev": 0})   # screen: ignored
        m = await self.until(ws, "layout", lambda m: m.get("own"))
        self.assertEqual((m["screen"], m["rev"], m["land"][0]["id"]), (a, 1, "lock"))
        self.assertNotIn("layout", self.app["pairing"].screens[b])
        await ws.send_json({"type": "layout", "land": cells(("media", 2, 2)), "rev": 0})               # stale
        m = await self.until(ws, "layout", lambda m: m.get("error"))
        self.assertEqual((m["stale"], m["rev"], m["land"][0]["id"]), (True, 1, "lock"))
        await ws.send_json({"type": "layout", "land": cells(("lock", 2, 2)), "rev": 1})                # not allowed
        m = await self.until(ws, "layout", lambda m: m.get("error"))
        self.assertIn("lock can be 1x1", m["error"])
        self.assertEqual(m["rev"], 1)
        await ws.send_json({"type": "layout", "reset": True, "rev": 1})
        m = await self.until(ws, "layout")
        self.assertEqual((m["own"], m["rev"]), (False, 2))                                # a reset moves on
        await wb.send_json({"type": "layout", "land": [], "rev": 0})                                  # no admin
        m = await self.until(wb, "result")
        self.assertFalse(m["ok"])
        self.assertNotIn("layout", self.app["pairing"].screens[b])
        for w in (ws, wb):
            await w.close()

    async def test_a_screen_reports_its_form_and_size(self):
        k, a = pair(self.app, ["view"])
        ws = await signed_in(self.c, key=k)
        await self.until(ws, "hello")
        for bad in ({"form": "watch", "orient": "land", "w": 1, "h": 1}, {"form": "phone", "orient": "up", "w": 1, "h": 1},
                    {"form": "phone", "orient": "port", "w": -1, "h": 1}, {"form": "phone", "orient": "port", "w": "9"}):
            await ws.send_json(dict({"type": "screen_info"}, **bad))
        await ws.send_json({"type": "screen_info", "form": "phone", "orient": "port", "w": 358, "h": 776})
        for _ in range(50):
            if self.app["pairing"].screens[a].get("form"):
                break
            await asyncio.sleep(0.02)
        s = (await self.get())["screens"][0]
        self.assertEqual((s["form"], s["bento"]), ("phone", {"port": [358, 776]}))
        await ws.close()

    async def test_the_assistant_sees_windows_on_any_home(self):
        self.app["state"]["msg"]["windows"] = json.dumps({"type": "windows", "items": [{"title": "Secret doc"}]})
        sv = self.app["settings"]
        sv.apply({"home": [t for t in sv.get("home") if t["id"] != "windows"],
                  "pages": [p for p in sv.get("pages") if p != "windows"]})
        self.assertNotIn("Secret doc", server.context_text(self.app))
        _k, a = pair(self.app, ["view"])
        await self.post(API, {"screen": a, "land": cells(("windows", 2, 1)), "rev": 0})
        self.assertEqual(layout.tile_ids(self.app), {t["id"] for t in sv.get("home")} | {"windows"})
        self.assertIn("Open windows: Secret doc", server.context_text(self.app))
        await self.post(API, {"screen": a, "reset": True})
        self.assertNotIn("Secret doc", server.context_text(self.app))

    async def test_the_grid_script_is_served(self):
        r = await self.c.get("/grid.js")
        self.assertEqual(r.status, 200)
        self.assertIn("javascript", r.headers["Content-Type"])
        self.assertIn("function pack(", await r.text())
        for page in ("index.html", "app.html"):
            self.assertIn('<script src="/grid.js"></script>', (Path(server.paths.web_dir()) / page).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
