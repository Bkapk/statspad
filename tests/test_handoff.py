# SPDX-License-Identifier: AGPL-3.0-or-later
"""iOS handoff: a paired Safari tab hands its pairing to the Home Screen app (pairing.py, step 6). Only a nonce
crosses the network; h = HMAC(key, "handoff|" + nonce) is derived on both sides and never sent."""
import contextlib
import io
import json
import tempfile
import unittest
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from statspad import access, pairing, server
from tests.helpers import ALL, Key, pair, signed_in
from tests.test_pairing import CFG, Clock, signs, store

IP = "192.168.1.40"
CN = "c1" * 16


def resume(p, nonce, h, ip=IP, cn=CN, sid=None, **over):
    """What the Home Screen app sends: its own nonce and HMAC(h, "resume|" + n + "|" + c), never h."""
    mac = over.pop("mac", None) or pairing.hmac_hex(h, "resume|%s|%s" % (nonce, cn))
    return p.submit_resume(nonce, sid, cn, mac, ip)


def derive(key, nonce):
    return pairing.hmac_hex(key, "handoff|" + nonce)


def unwrap(h, cn, wrapped):
    pad = bytes.fromhex(pairing.hmac_hex(h, "wrap|" + cn))
    return bytes(a ^ b for a, b in zip(bytes.fromhex(wrapped), pad)).decode()


def parent_screen(p, perms=ALL, name="Mark's iPad", ip=IP):
    key, sid = pair({"pairing": p}, perms, name, ip)
    return key, sid


class Handoff(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.p, _ = store(self.clock)
        self.key, self.sid = parent_screen(self.p)

    def start(self, ip=IP):
        h = self.p.handoff_start(self.sid, ip)
        return h["n"], derive(self.key, h["n"])

    def test_happy_path(self):
        n, h = self.start()
        self.assertRegex(n, r"^[0-9a-f]{32}$")
        st, b = resume(self.p, n, h, sid=self.sid)
        self.assertEqual((st, b["status"]), (200, "approved"))
        child = b["screen"]
        self.assertEqual(child["name"], "Mark's iPad (Home Screen)")
        self.assertEqual(child["perms"], ALL)                                   # the parent's rights move
        self.assertNotEqual(child["id"], self.sid)
        ckey = unwrap(h, CN, b["wrapped"])
        self.assertTrue(signs(self.p, ckey, child["id"], IP))
        self.assertNotIn(ckey, json.dumps(b))                                   # wrapped, never plain
        self.assertIn(child["id"], [j["id"] for j in self.p.recent()])          # "paired · Undo" on the PC
        self.assertIn(self.sid, self.p.screens)                                 # the parent lives until the sign-in

    def test_parent_is_revoked_after_the_childs_first_sign_in(self):
        n, h = self.start()
        _, b = resume(self.p, n, h, sid=self.sid)
        gone = []
        self.p.on_revoke.append(gone.append)
        self.assertEqual(self.p.complete_handoff(b["screen"]["id"]), self.sid)
        self.assertEqual(gone, [self.sid])
        self.assertNotIn(self.sid, self.p.screens)
        self.assertIn(b["screen"]["id"], self.p.screens)
        self.assertIsNone(self.p.complete_handoff(b["screen"]["id"]))           # once
        self.assertEqual(self.p.complete_handoff(self.sid), None)

    def test_the_childs_home_layout_and_settings_come_with_it(self):
        """Revoking the parent deletes its record, and its own Home layout with it: move that first (Proof: rev 7
        became the default, rev 0)."""
        from statspad import layout
        lay = {"v": 1, "rev": 7, "land": [], "port": None}
        self.p.set_layout(self.sid, lay)
        self.p.set_form(self.sid, "tablet", "land", [1180, 780])
        n, h = self.start()
        _, b = resume(self.p, n, h, sid=self.sid)
        cid = b["screen"]["id"]
        self.p.set_perms(self.sid, ["view"])                                    # changed on the PC meanwhile
        self.assertEqual(self.p.complete_handoff(cid), self.sid)
        child = self.p.screens[cid]
        self.assertEqual(child["layout"], lay)
        self.assertEqual(layout.rev_of(child), 7)
        self.assertEqual((child["form"], child["bento"]), ("tablet", {"land": [1180, 780]}))
        self.assertEqual(child["perms"], ["view"])
        self.assertEqual(child["name"], "Mark's iPad (Home Screen)")            # its own name stays
        # a reset parent: the revision floor moves too, so an old editor stays stale
        key2, sid2 = parent_screen(self.p, name="Pad 2")
        self.p.set_layout(sid2, lay)
        self.p.set_layout(sid2, None)
        h2 = self.p.handoff_start(sid2, IP)["n"]
        _, b2 = resume(self.p, h2, derive(key2, h2), sid=sid2)
        self.p.complete_handoff(b2["screen"]["id"])
        self.assertEqual(layout.rev_of(self.p.screens[b2["screen"]["id"]]), 8)

    def test_revoking_the_parent_removes_its_pending_child(self):
        """Shield M1: a child made but not yet signed in must not outlive the parent."""
        n, h = self.start()
        _, b = resume(self.p, n, h, sid=self.sid)
        cid = b["screen"]["id"]
        gone = []
        self.p.on_revoke.append(gone.append)
        self.p.revoke(self.sid)
        self.assertEqual(sorted(gone), sorted([self.sid, cid]))
        self.assertNotIn(cid, self.p.screens)
        self.assertFalse(signs(self.p, unwrap(h, CN, b["wrapped"]), cid, IP))

    def test_demoting_the_parent_demotes_its_pending_child(self):
        n, h = self.start()
        _, b = resume(self.p, n, h, sid=self.sid)
        cid = b["screen"]["id"]
        self.p.set_perms(self.sid, ["view"])
        self.assertEqual(self.p.screens[cid]["perms"], ["view"])
        pass
        self.p.set_perms(cid, ALL)
        self.assertEqual(self.p.screens[cid]["perms"], ALL)

    def test_one_pending_child_per_parent(self):
        """Shield M2: a second handoff completing revokes the earlier pending child."""
        n1, h1 = self.start()
        _, b1 = resume(self.p, n1, h1, sid=self.sid)
        n2, h2 = self.start()
        _, b2 = resume(self.p, n2, h2, sid=self.sid)
        self.assertNotIn(b1["screen"]["id"], self.p.screens)
        self.assertIn(b2["screen"]["id"], self.p.screens)
        self.assertEqual(len(self.p.pending_children(self.sid)), 1)
        # a child that already signed in is not pending any more, and stays
        self.p.complete_handoff(b2["screen"]["id"])
        self.assertIn(b2["screen"]["id"], self.p.screens)

    def test_a_plain_screen_never_revokes_anything(self):
        key2, sid2 = parent_screen(self.p, name="Other")
        self.assertIsNone(self.p.complete_handoff(sid2))
        self.assertIn(self.sid, self.p.screens)

    def test_single_use(self):
        n, h = self.start()
        self.assertEqual(resume(self.p, n, h, sid=self.sid)[0], 200)
        st, b = resume(self.p, n, h, sid=self.sid)
        self.assertEqual((st, b["error"]), (403, "expired"))
        self.assertEqual(len(self.p.screens), 2)

    def test_expires_after_two_minutes(self):
        n, h = self.start()
        self.clock.t += pairing.HANDOFF_TTL - 1
        self.assertEqual(self.p.handoffs[n]["expires"] - self.clock.t, 1)
        self.clock.t += 2
        st, b = resume(self.p, n, h, sid=self.sid)
        self.assertEqual((st, b["error"]), (403, "expired"))
        self.assertEqual(self.p.handoffs, {})

    def test_another_address_is_refused_and_does_not_burn_it(self):
        n, h = self.start()
        st, b = resume(self.p, n, h, ip="192.168.1.99", sid=self.sid)
        self.assertEqual((st, b["error"]), (403, "expired"))
        self.assertEqual(resume(self.p, n, h, sid=self.sid)[0], 200)            # the right address still works

    def test_wrong_proof_or_screen_is_refused(self):
        n, h = self.start()
        for bad in (pairing.hmac_hex("x" * 64, "resume|%s|%s" % (n, CN)), "0" * 64, "short", None, 7):
            st, b = self.p.submit_resume(n, self.sid, CN, bad, IP)
            self.assertEqual((st, b["error"]), (403, "expired"), bad)
        self.p.code_ip.until.clear()                                             # (the lockout is tested apart)
        self.assertEqual(self.p.submit_resume(n, "s" + "0" * 16, CN, pairing.hmac_hex(h, "resume|%s|%s" % (n, CN)), IP)[0], 403)
        self.assertEqual(self.p.submit_resume("zz", self.sid, CN, "0" * 64, IP)[0], 403)
        self.assertEqual(self.p.submit_resume(n, self.sid, "bad", pairing.hmac_hex(h, "resume|%s|bad" % n), IP)[0], 403)
        self.assertEqual(len(self.p.screens), 1)
        self.assertEqual(resume(self.p, n, h, sid=self.sid)[0], 200)            # not burned by wrong guesses
        # the proof is bound to the screen's key: a handoff derived from another key is no good
        n2 = self.p.handoff_start(self.sid, IP)["n"]
        self.assertEqual(resume(self.p, n2, derive("y" * 22, n2), sid=self.sid)[0], 403)

    def test_every_refusal_says_the_same_thing(self):
        n, h = self.start()
        outs = []
        outs.append(resume(self.p, n, h, ip="192.168.1.99", sid=self.sid))
        outs.append(self.p.submit_resume(n, self.sid, CN, "0" * 64, IP))
        outs.append(resume(self.p, "ab" * 16, h, sid=self.sid))
        self.clock.t += 500
        outs.append(resume(self.p, n, h, sid=self.sid))
        self.assertEqual(len({json.dumps(o, sort_keys=True) for o in outs}), 1)

    def test_failures_count_per_address_only(self):
        n, h = self.start()
        offer = self.p.new_code()
        for _ in range(4):
            self.p.submit_resume(n, self.sid, CN, "0" * 64, "192.168.1.99")
        self.assertEqual(self.p.code_all.fails, {})                              # never the shared "*" counter
        self.assertEqual(self.p.code["fails"], 0)                                # never a code's fail count
        self.assertEqual(self.p.code_all.blocked("*"), 0)
        self.assertEqual(len(self.p.code_ip.fails["192.168.1.99"]), 4)
        self.p.submit_resume(n, self.sid, CN, "0" * 64, "192.168.1.99")           # the 5th: that address is locked
        self.assertEqual(self.p.submit_resume(n, self.sid, CN, "0" * 64, "192.168.1.99")[0], 429)
        self.assertEqual(self.p.code_all.blocked("*"), 0)
        self.assertEqual(self.p.code["code"], offer["code"])                     # the pairing code still works
        self.assertEqual(self.p.submit(offer["code"], "x", "192.168.1.5")[0], 200)
        self.assertEqual(resume(self.p, n, h, sid=self.sid)[0], 200)             # and so does the owner's address

    def test_a_new_handoff_ends_the_old_one(self):
        n1, h1 = self.start()
        n2, h2 = self.start()
        self.assertNotEqual(n1, n2)
        self.assertEqual(list(self.p.handoffs), [n2])
        self.assertEqual(resume(self.p, n1, h1, sid=self.sid)[0], 403)
        self.assertEqual(resume(self.p, n2, h2, sid=self.sid)[0], 200)

    def test_end_kills_it(self):
        n, h = self.start()
        self.p.handoff_end(self.sid)
        self.assertEqual(resume(self.p, n, h, sid=self.sid)[0], 403)

    def test_a_revoked_screen_has_no_handoff(self):
        n, h = self.start()
        self.p.revoke(self.sid)
        self.assertEqual(resume(self.p, n, h, sid=self.sid)[0], 403)
        self.assertIsNone(self.p.handoff_start(self.sid, IP))

    def test_ai_clients_get_none(self):
        _, s = self.p.add_screen("AI", ["view"], "127.0.0.1", kind="mcp")
        self.assertIsNone(self.p.handoff_start(s["id"], "127.0.0.1"))

    def test_full_checked_first_and_the_handoff_survives(self):
        n, h = self.start()
        self.p.screens.update({"s%016x" % i: {"id": "s%016x" % i, "name": "x", "salt": "a", "perms": [],
                                              "created": 1} for i in range(pairing.MAX_SCREENS)})
        st, b = resume(self.p, n, h, sid=self.sid)
        self.assertEqual((st, b["error"]), (409, "full"))
        self.assertIn(n, self.p.handoffs)

    def test_long_and_repeated_names(self):
        p, _ = store()
        key, sid = parent_screen(p, name="N" * 40)
        h = p.handoff_start(sid, IP)["n"]
        _, b = p.submit_resume(h, sid, CN, pairing.hmac_hex(derive(key, h), "resume|%s|%s" % (h, CN)), IP)
        self.assertLessEqual(len(b["screen"]["name"]), pairing.NAME_MAX)
        self.assertTrue(b["screen"]["name"].endswith(pairing.HANDOFF_SUFFIX))
        h2 = p.handoff_start(b["screen"]["id"], IP)["n"]
        ckey = unwrap(derive(key, h), CN, b["wrapped"])
        st, b2 = p.submit_resume(h2, b["screen"]["id"], CN, pairing.hmac_hex(derive(ckey, h2), "resume|%s|%s" % (h2, CN)), IP)
        self.assertEqual(b2["screen"]["name"], b["screen"]["name"])               # not "(Home Screen) (Home Screen)"

    def test_nothing_is_saved_but_the_new_screen(self):
        n, h = self.start()
        resume(self.p, n, h, sid=self.sid)
        text = (self.p.dir / "pairing.json").read_text(encoding="utf-8")
        for secret in (n, h, CN):
            self.assertNotIn(secret, text)


class OverHttp(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp()
        self.app = server.make_app(dict(CFG), self.dir)
        self.c = TestClient(TestServer(self.app))
        await self.c.start_server()

    async def asyncTearDown(self):
        await self.c.close()

    async def handoff(self, ws):
        await ws.send_json({"type": "handoff"})
        while (m := await ws.receive_json(timeout=5))["type"] not in ("handoff", "result"):
            pass
        return m

    async def test_safari_to_home_screen_end_to_end(self):
        key, sid = pair(self.app, ALL, "Kitchen iPad")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(access, "link_from_pc", return_value=False):
            parent = await signed_in(self.c, key=key)
            m = await self.handoff(parent)
            self.assertEqual((m["type"], m["ttl"]), ("handoff", 120))
            n, h = m["n"], derive(key, m["n"])
            self.assertNotIn(h, json.dumps(m))                                  # only the nonce crosses
            body = {"n": n, "s": sid, "c": CN, "m": pairing.hmac_hex(h, "resume|%s|%s" % (n, CN))}
            r = await self.c.post("/pair/resume", json=body)
            raw = await r.text()
            self.assertEqual(r.status, 200, raw)
            b = json.loads(raw)
            self.assertEqual(b["screen"]["name"], "Kitchen iPad (Home Screen)")
            self.assertEqual(b["screen"]["perms"], ALL)
            self.assertTrue(b["host"].endswith(".local"))
            ckey = Key(unwrap(h, CN, b["wrapped"]))
            ckey.sid = b["screen"]["id"]
            for secret in (h, body["m"], str(ckey)):
                self.assertNotIn(secret, raw)
            self.assertIn(sid, self.app["pairing"].screens)                     # not yet
            child = await signed_in(self.c, key=ckey)                           # the child's first good sign-in
            seen = []
            while True:                                                         # the Safari tab is told, then closed
                msg = await parent.receive(timeout=5)
                if msg.type.name != "TEXT":
                    break
                seen.append(json.loads(msg.data).get("type"))
            self.assertIn("revoked", seen)
            self.assertNotIn(sid, self.app["pairing"].screens)
            self.assertIn(ckey.sid, self.app["pairing"].screens)
            r = await self.c.post("/pair/resume", json=body)                    # used once
            self.assertEqual((r.status, (await r.json())["error"]), (403, "expired"))
            await child.close()
        log = out.getvalue()
        for secret in (n, h, body["m"], str(ckey), str(key)):
            self.assertNotIn(secret, log)                                        # never printed
        self.assertIn("Kitchen iPad", log)

    async def test_refused_from_this_pc_and_from_outside_the_lan(self):
        key, sid = pair(self.app)
        parent = await signed_in(self.c, key=key)
        m = await self.handoff(parent)
        h = derive(key, m["n"])
        body = {"n": m["n"], "s": sid, "c": CN, "m": pairing.hmac_hex(h, "resume|%s|%s" % (m["n"], CN))}
        r = await self.c.post("/pair/resume", json=body)                         # the test client IS this PC
        self.assertEqual((r.status, (await r.json())["error"]), (403, "pc"))
        self.app["cfg"]["allow_public"] = True                                   # past the network guard, to the gate
        with mock.patch.object(access, "link_from_pc", return_value=False), \
                mock.patch.object(access, "is_lan", return_value=False):
            r = await self.c.post("/pair/resume", json=body)
            self.assertEqual((r.status, (await r.json())["error"]), (403, "pc"))
        self.assertEqual(len(self.app["pairing"].screens), 1)
        with mock.patch.object(access, "link_from_pc", return_value=False):      # and it still works from the LAN
            self.assertEqual((await self.c.post("/pair/resume", json=body)).status, 200)
        await parent.close()

    async def test_wrong_proof_over_http_is_generic_and_leaks_nothing(self):
        key, sid = pair(self.app)
        parent = await signed_in(self.c, key=key)
        m = await self.handoff(parent)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(access, "link_from_pc", return_value=False):
            r = await self.c.post("/pair/resume", json={"n": m["n"], "s": sid, "c": CN, "m": "ab" * 32})
            raw = await r.text()
        self.assertEqual(r.status, 403)
        self.assertEqual(json.loads(raw), {"error": "expired", "message": "Link expired, enter the code."})
        for secret in (m["n"], "ab" * 32):
            self.assertNotIn(secret, raw + out.getvalue())
        await parent.close()

    async def test_the_owner_role_moves_with_the_screen(self):
        key, sid = pair(self.app)
        ob = self.app["onboard"]
        ob.state.owner = sid
        parent = await signed_in(self.c, key=key)
        m = await self.handoff(parent)
        h = derive(key, m["n"])
        with mock.patch.object(access, "link_from_pc", return_value=False):
            r = await self.c.post("/pair/resume", json={"n": m["n"], "s": sid, "c": CN,
                                                        "m": pairing.hmac_hex(h, "resume|%s|%s" % (m["n"], CN))})
        b = await r.json()
        ckey = Key(unwrap(h, CN, b["wrapped"]))
        ckey.sid = b["screen"]["id"]
        child = await signed_in(self.c, key=ckey)
        self.assertEqual(ob.state.owner, ckey.sid)
        await child.close()

    async def test_end_over_the_socket_and_one_live_per_screen(self):
        key, sid = pair(self.app)
        ws = await signed_in(self.c, key=key)
        await self.handoff(ws)                            # the first one, replaced by the next
        b = await self.handoff(ws)
        self.assertEqual(list(self.app["pairing"].handoffs), [b["n"]])
        await ws.send_json({"type": "handoff", "op": "end"})
        await ws.send_json({"type": "ping", "t": 1})
        while (await ws.receive_json(timeout=5))["type"] != "pong":
            pass
        self.assertEqual(self.app["pairing"].handoffs, {})
        await ws.close()

    async def test_nothing_without_a_sign_in(self):
        ws = await self.c.ws_connect("/ws")
        await ws.receive_json(timeout=5)
        await ws.send_json({"type": "handoff"})
        m = await ws.receive_json(timeout=access.AUTH_WAIT + 2)
        self.assertFalse(m.get("ok", False))
        self.assertEqual(self.app["pairing"].handoffs, {})


if __name__ == "__main__":
    unittest.main()
