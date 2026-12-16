# SPDX-License-Identifier: AGPL-3.0-or-later
"""W2: pairing, keys, permissions, revoke, LAN-only and DNS-rebinding guards. No network beyond loopback, no
keychain (tests/__init__ turns it off), no mDNS."""
import asyncio
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from statspad import access, modules, pairing, server
from tests.helpers import ALL, Key, WINDOWS_FEATURES, answer, pair, signed_in


def able(*ids):
    """These modules can run on the test PC (CFG turns the PC, the assistant and media off). Tests about screen
    permissions use it so the module gate (W4) isn't what drops the message."""
    stack = contextlib.ExitStack()
    for mid in ids:
        stack.enter_context(mock.patch.object(modules.BY_ID[mid], "needs", None))
    return stack

CFG = {"lhm_url": "", "actions": [
    {"id": "mute", "label": "Mute", "group": "Media", "icon": "mute", "type": "volume", "key": "mute"}],
    "location": None, "markets": [], "usage": False, "media": False, "pc": False, "battery": False,
    "assistant": {"enabled": False, "actions": ["mute"]}}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def signs(p, key, sid, ip, nonce="e" * 32):
    """Sign in the way the page does, straight against the store."""
    return p.authenticate(sid, nonce, pairing.hmac_hex(key, "auth|" + nonce), ip)


def store(clock=None):
    d = tempfile.mkdtemp()
    return pairing.Pairing(d, pairing.Secrets(d, use_keyring=False), clock=clock or Clock()), Path(d)


class Flow(unittest.TestCase):
    def test_code_request_approve_collect(self):
        p, d = store()
        code = p.new_code()["code"]
        self.assertRegex(code, r"^\d{6}$")
        st, body = p.submit(code, "  Kitchen   iPad ", "192.168.1.30")
        self.assertEqual(st, 200)
        rid = body["request"]
        self.assertEqual(p.collect(rid), {"status": "pending"})
        [q] = p.pending()
        self.assertEqual((q["name"], q["ip"]), ("Kitchen iPad", "192.168.1.30"))
        s = p.decide(q["id"], True)
        self.assertEqual(s["perms"], ["view", "media"])                    # remote and macros start off
        r = p.collect(rid)
        self.assertEqual(r["status"], "approved")
        key = r["key"]
        self.assertGreaterEqual(len(key), 22)                              # 16 bytes, base64url
        self.assertEqual(p.collect(rid), {"status": "expired"})           # handed out once
        self.assertEqual(signs(p, key, s["id"], "192.168.1.30")["id"], s["id"])
        saved = (d / "pairing.json").read_text()
        self.assertNotIn(key, saved)                                       # derived from the pepper; not stored
        self.assertNotIn(p.secrets.get("pepper"), saved)
        self.assertEqual(json.loads(saved)["screens"][0]["salt"], p.screens[s["id"]]["salt"])

    def test_sign_in_is_challenge_response(self):
        p, _ = store()
        key, sid = pair({"pairing": p})
        n1, n2 = "a" * 32, "b" * 32
        mac = pairing.hmac_hex(key, "auth|" + n1)
        self.assertIsNotNone(p.authenticate(sid, n1, mac, "10.0.0.2"))
        self.assertIsNone(p.authenticate(sid, n2, mac, "10.0.0.2"))         # a captured answer doesn't replay
        self.assertIsNone(p.authenticate("s" + "0" * 16, n1, mac, "10.0.0.2"))
        self.assertIsNone(p.authenticate(sid, n1, key, "10.0.0.2"))          # the bare key is not an answer

    def test_check_number_on_both_sides(self):
        p, _ = store()
        st, body = p.submit(p.new_code()["code"], "A", "10.0.0.2")
        self.assertRegex(body["check"], r"^\d{4}$")
        self.assertEqual(p.pending()[0]["check"], body["check"])

    def test_proof_is_bound_to_nonce_host_and_port(self):
        p, _ = store()
        key, sid = pair({"pairing": p})
        n = "c" * 32
        good = p.proof(sid, n, "192.168.1.5", 8790)
        want = pairing.hmac_hex(pairing.hmac_hex(key, "proof"), "%s|192.168.1.5|8790" % n)
        self.assertEqual(good, want)
        self.assertNotEqual(p.proof(sid, n, "192.168.1.6", 8790), good)
        self.assertNotEqual(p.proof(sid, "d" * 32, "192.168.1.5", 8790), good)
        self.assertIsNone(p.proof(sid, "short", "192.168.1.5", 8790))
        self.assertIsNone(p.proof("s-unknown", n, "192.168.1.5", 8790))

    def test_secret_file_is_created_private(self):
        d = tempfile.mkdtemp()
        s = pairing.Secrets(d, use_keyring=False)
        s.get("pepper")
        self.assertFalse((Path(d) / ".secrets.tmp").exists())
        import os
        if os.name != "nt":
            self.assertEqual((Path(d) / ".secrets.json").stat().st_mode & 0o777, 0o600)

    def test_code_is_single_use(self):
        p, _ = store()
        code = p.new_code()["code"]
        self.assertEqual(p.submit(code, "A", "10.0.0.2")[0], 200)
        self.assertEqual(p.submit(code, "B", "10.0.0.3")[0], 403)

    def test_code_expires(self):
        clock = Clock()
        p, _ = store(clock)
        code = p.new_code()["code"]
        clock.t += pairing.CODE_TTL + 1
        self.assertEqual(p.submit(code, "A", "10.0.0.2"), (403, {"error": "Wrong or expired code"}))

    def test_request_expires_without_a_decision(self):
        clock = Clock()
        p, _ = store(clock)
        rid = p.submit(p.new_code()["code"], "A", "10.0.0.2")[1]["request"]
        short = p.requests[rid]["id"]
        clock.t += pairing.REQUEST_TTL + 1
        self.assertEqual(p.collect(rid), {"status": "expired"})
        with self.assertRaises(KeyError):
            p.decide(short, True)

    def test_denied(self):
        p, _ = store()
        rid = p.submit(p.new_code()["code"], "A", "10.0.0.2")[1]["request"]
        self.assertIsNone(p.decide(p.requests[rid]["id"], False))
        self.assertEqual(p.collect(rid), {"status": "denied"})
        self.assertEqual(p.screens, {})

    def test_new_code_replaces_the_old_one(self):
        p, _ = store()
        old = p.new_code()["code"]
        new = p.new_code()["code"]
        if old != new:
            self.assertEqual(p.submit(old, "A", "10.0.0.2")[0], 403)
        self.assertEqual(p.submit(new, "A", "10.0.0.2")[0], 200)

    def test_permissions_are_validated(self):
        p, _ = store()
        rid = p.submit(p.new_code()["code"], "A", "10.0.0.2")[1]["request"]
        short = p.requests[rid]["id"]
        for bad in (["media"], ["view", "root"], "view", [1]):
            with self.assertRaises(ValueError):
                p.decide(short, True, bad)
        s = p.decide(short, True, ["macros", "view"])
        self.assertEqual(s["perms"], ["view", "macros"])
        with self.assertRaises(ValueError):
            p.set_perms(s["id"], [])

    def test_revoke_rename_and_callback(self):
        p, _ = store()
        gone = []
        p.on_revoke.append(gone.append)
        rid = p.submit(p.new_code()["code"], "A", "10.0.0.2")[1]["request"]
        s = p.decide(p.requests[rid]["id"], True)
        key = p.collect(rid)["key"]
        p.rename(s["id"], "Desk <b>")
        self.assertEqual(p.list()[0]["name"], "Desk <b>")                  # stored as text; the page escapes it
        p.revoke(s["id"])
        self.assertEqual(gone, [s["id"]])
        self.assertIsNone(signs(p, key, s["id"], "10.0.0.2"))
        with self.assertRaises(KeyError):
            p.revoke(s["id"])

    def test_store_survives_a_restart(self):
        p, d = store()
        rid = p.submit(p.new_code()["code"], "A", "10.0.0.2")[1]["request"]
        s = p.decide(p.requests[rid]["id"], True)
        key = p.collect(rid)["key"]
        again = pairing.Pairing(d, pairing.Secrets(d, use_keyring=False))
        self.assertEqual(again.device["id"], p.device["id"])
        self.assertIsNotNone(signs(again, key, s["id"], "10.0.0.2"))


def link_try(p, token, ip="192.168.1.40", name="Phone", nonce="1f" * 16, **kw):
    return p.submit_link(nonce, pairing.hmac_hex(token, "link|" + nonce), name, ip, **kw)


def unwrap(token, nonce, wrapped):
    pad = bytes.fromhex(pairing.hmac_hex(token, "wrap|" + nonce))
    return bytes(a ^ b for a, b in zip(bytes.fromhex(wrapped), pad)).decode()


class LinkPairing(unittest.TestCase):
    """Part D: the must-haves of the pairing link."""

    def test_one_tap_gives_a_plain_screen_and_a_working_key(self):
        p, _ = store()
        token = p.new_code()["token"]
        self.assertRegex(token, r"^[A-Za-z0-9_-]{22}$")
        st, b = link_try(p, token)
        self.assertEqual((st, b["status"]), (200, "approved"))
        self.assertEqual(b["screen"]["perms"], list(pairing.DEFAULT_PERMS))           # A: default permissions only
        key = unwrap(token, "1f" * 16, b["wrapped"])
        self.assertTrue(signs(p, key, b["screen"]["id"], "192.168.1.40"))
        self.assertNotIn("key", b)
        self.assertEqual([j["id"] for j in p.recent()], [b["screen"]["id"]])

    def test_single_use_and_it_ends_the_code_too(self):
        p, _ = store()
        offer = p.new_code()
        self.assertEqual(link_try(p, offer["token"])[0], 200)
        self.assertEqual(link_try(p, offer["token"], nonce="2e" * 16)[1]["error"], "used")
        self.assertEqual(p.submit(offer["code"], "x", "192.168.1.41")[0], 403)
        offer = p.new_code()                                                             # and the other way round
        self.assertEqual(p.submit(offer["code"], "x", "192.168.1.41")[0], 200)
        self.assertEqual(link_try(p, offer["token"])[0], 403)

    def test_new_link_cancels_the_old_one(self):
        p, _ = store()
        old = p.new_code()["token"]
        p.new_code()
        self.assertEqual(link_try(p, old)[0], 403)

    def test_expires_and_dies_when_the_pairing_view_closes(self):
        clock = Clock()
        p, _ = store(clock)
        o = p.new_code(view="v1")
        for _ in range(30):                                                             # the view polls: alive
            clock.t += 20
            p.pending("v1", o["offer"])
        clock.t += pairing.CODE_TTL - 600 + 1
        self.assertEqual(link_try(p, o["token"])[0], 403, "10 minutes at most")
        token = p.new_code(view="v1")["token"]
        clock.t += pairing.LINK_IDLE + 1                                                 # nobody looks any more
        self.assertEqual(link_try(p, token)[0], 403)
        o = p.new_code(view="v1")
        p.leave("v1")                                                                   # the view closed: at once
        self.assertEqual(link_try(p, o["token"])[0], 403)
        self.assertEqual(p.submit(o["code"], "x", "192.168.1.41")[0], 403)

    def test_every_pairing_view_shows_the_same_offer(self):
        """Setup, the app and the CLI each opened their own offer and so cancelled the QR the others showed."""
        clock = Clock()
        p, _ = store(clock)
        a = p.new_code(fresh=False, view="setup")
        b = p.new_code(fresh=False, view="app")
        self.assertEqual((a["offer"], a["token"], a["code"]), (b["offer"], b["token"], b["code"]))
        for _ in range(10):
            clock.t += 10
            p.pending("setup", a["offer"])
        self.assertEqual(p.new_code(fresh=False, view="cli")["expires_in"], pairing.CODE_TTL - 100)
        c = p.new_code(view="app")                                                      # "New link" in the app
        self.assertNotEqual(c["offer"], a["offer"])
        self.assertEqual(p.offer(), c["offer"])                                         # setup sees it differs...
        self.assertEqual(p.new_code(fresh=False, view="setup")["token"], c["token"])     # ...and moves to it
        self.assertEqual(link_try(p, a["token"])[0], 403)
        self.assertEqual(link_try(p, c["token"])[0], 200)

    def test_a_view_showing_an_old_offer_keeps_nothing_alive(self):
        clock = Clock()
        p, _ = store(clock)
        a = p.new_code(view="setup")
        c = p.new_code(view="app")                                                      # then the app went away
        for _ in range(pairing.LINK_IDLE // 10 + 2):
            clock.t += 10
            p.pending("setup", a["offer"])
        self.assertEqual(link_try(p, c["token"])[0], 403)
        self.assertIsNone(p.offer())

    def test_the_offer_ends_with_the_last_view(self):
        p, _ = store()
        o = p.new_code(fresh=False, view="setup")
        p.new_code(fresh=False, view="cli")
        p.leave("setup")
        self.assertEqual(p.offer(), o["offer"], "the CLI still shows it")
        p.leave("cli")
        self.assertIsNone(p.offer())
        self.assertEqual(link_try(p, o["token"])[0], 403)

    def test_a_late_poll_from_a_view_that_left_does_not_bring_it_back(self):
        """A poll held in flight while the app left reached the server after its stop."""
        p, _ = store()
        o = p.new_code(fresh=False, view="app")
        p.new_code(fresh=False, view="setup")
        p.leave("app")
        p.pending("app", o["offer"])                                                    # the late poll
        self.assertIsNone(p.keep("app", o["offer"]), "it is told to rejoin, not kept")
        p.leave("setup")
        self.assertIsNone(p.offer())
        self.assertEqual(link_try(p, o["token"])[0], 403)

    def test_a_dropped_view_rejoins_by_asking_for_the_offer(self):
        clock = Clock()
        p, _ = store(clock)
        o = p.new_code(fresh=False, view="setup")
        p.new_code(fresh=False, view="app")
        for _ in range(pairing.LINK_IDLE // 10 + 2):                                                              # the app was throttled
            clock.t += 10
            self.assertEqual(p.keep("setup", o["offer"]), o["offer"])
        self.assertIsNone(p.keep("app", o["offer"]))
        self.assertEqual(p.new_code(fresh=False, view="app")["offer"], o["offer"], "same QR, joined again")

    def test_a_killed_last_view_ends_the_code_too(self):
        """The link died after the grace, the 6-digit code didn't."""
        clock = Clock()
        p, _ = store(clock)
        o = p.new_code(view="app")
        clock.t += pairing.LINK_IDLE + 1
        self.assertIsNone(p.offer())
        self.assertEqual(p.submit(o["code"], "x", "192.168.1.41")[0], 403)

    def test_permissions_asked_in_the_terminal_are_granted_wherever_it_is_approved(self):
        """Setup approved a `statspad pair view remote` request with the defaults, and the
        terminal never heard."""
        for how in ("link", "code"):
            p, _ = store()
            o = p.new_code(fresh=False, view="setup")
            self.assertFalse(o["approve"])
            c = p.new_code(fresh=False, view="cli", perms=["view", "remote"])
            self.assertEqual((c["offer"], c["approve"], c["perms"]), (o["offer"], True, ["view", "remote"]))
            if how == "link":
                st, b = link_try(p, o["token"])
                self.assertEqual((st, b["status"]), (200, "pending"), how)
            else:
                self.assertEqual(p.submit(o["code"], "Tab", "192.168.1.41")[0], 200, how)
            [q] = p.pending()
            self.assertEqual(q["perms"], ["view", "remote"], how)
            s = p.decide(q["id"], True)                                                  # setup: no perms sent
            self.assertEqual(s["perms"], ["view", "remote"], how)
            [d] = p.decided
            self.assertEqual((d["offer"], d["status"], d["screen"]["id"]), (o["offer"], "approved", s["id"]), how)
        p, _ = store()
        o = p.new_code(view="cli", perms=["view", "remote"])
        p.submit(o["code"], "Tab", "192.168.1.41")
        p.decide(p.pending()[0]["id"], False)
        self.assertEqual(p.decided[0]["status"], "denied")
        o = p.new_code(view="cli-1", perms=["view", "remote"])                       # two terminals
        with self.assertRaisesRegex(ValueError, "view, remote"):
            p.new_code(fresh=False, view="cli-2", perms=["view"])
        self.assertEqual(p.new_code(fresh=False, view="cli-2", perms=["view", "remote"])["offer"], o["offer"])
        self.assertEqual(p.new_code(fresh=False, view="cli-3")["perms"], ["view", "remote"])   # shown, not changed
        p.leave("cli-2")                                         # the second one with the same list exits
        self.assertEqual(p.link["perms"], ["view", "remote"], "cli-1 still asks for them")
        for how in ("link", "code"):
            o = p.new_code(view="cli-1", perms=["view", "remote"])
            p.new_code(fresh=False, view="cli-2", perms=["view", "remote"])
            p.new_code(fresh=False, view="app")
            p.leave("cli-2")
            if how == "link":
                link_try(p, o["token"])
            else:
                p.submit(o["code"], "Tab", "192.168.1.41")
            self.assertEqual(p.decide(p.pending()[0]["id"], True)["perms"], ["view", "remote"], how)
        clock = Clock()
        p, _ = store(clock)
        o = p.new_code(view="cli-1", perms=["view", "remote"])
        p.new_code(fresh=False, view="cli-2", perms=["view", "remote"])
        for _ in range(pairing.LINK_IDLE // 10 + 2):                                       # cli-2 killed, cli-1 still polls
            clock.t += 10
            p.keep("cli-1", o["offer"])
        self.assertEqual(p.link["perms"], ["view", "remote"])
        p.leave("cli-1")
        self.assertIsNone(p.offer())
        o = p.new_code(view="cli-1", perms=["view", "remote"])
        self.assertNotEqual(p.new_code(view="cli-2", perms=["view"])["offer"], o["offer"])      # "New link": its own
        o = p.new_code(view="app")
        p.new_code(fresh=False, view="cli", perms=["view", "admin"])
        p.leave("cli")                                                                  # the terminal stopped
        self.assertEqual((p.offer(), p.link["perms"], p.link["approve"]), (o["offer"], None, True))
        with self.assertRaises(ValueError):
            p.new_code(fresh=False, view="cli", perms=["fly"])
        self.assertEqual(p.offer(), o["offer"], "a bad list changes nothing")
        self.assertIsNone(p.link["perms"])

    def test_a_view_asking_for_the_click_makes_the_shared_offer_wait_for_it(self):
        p, _ = store()
        o = p.new_code(fresh=False, view="app")
        self.assertFalse(o["approve"])
        self.assertTrue(p.new_code(approve=True, fresh=False, view="setup-on-a-screen")["approve"])
        st, b = link_try(p, o["token"])
        self.assertEqual((st, b["status"]), (200, "pending"))

    def test_pairings_carry_the_offer_they_used(self):
        p, _ = store()
        o = p.new_code()
        _, b = link_try(p, o["token"])
        self.assertEqual(p.recent()[0]["offer"], o["offer"])
        o2 = p.new_code()
        p.submit(o2["code"], "Tab", "192.168.1.41")
        self.assertEqual(p.pending()[0]["offer"], o2["offer"])

    def test_ask_first_admin_offers_and_the_owner_need_the_click(self):
        for setup in ("ask_first", "approve", "need_click"):
            p, _ = store()
            if setup == "ask_first":
                p.set_ask_first(True)
            token = p.new_code(approve=setup == "approve")["token"]
            st, b = link_try(p, token, need_click=setup == "need_click")
            self.assertEqual((st, b["status"]), (200, "pending"), setup)
            self.assertNotIn("wrapped", b)
            self.assertEqual(p.list(), [], setup)
            self.assertEqual([q["check"] for q in p.pending()], [b["check"]])
        p2 = pairing.Pairing(p.dir, p.secrets)
        self.assertFalse(p2.ask_first)
        p.set_ask_first(True)
        self.assertTrue(pairing.Pairing(p.dir, p.secrets).ask_first)                    # kept in pairing.json

    def test_wrong_proofs_lock_one_address_only_and_never_burn_the_link(self):
        p, _ = store()
        token = p.new_code()["token"]
        for i in range(40):
            p.submit_link("3c" * 16, "0" * 64, "x", "192.168.1.%d" % (100 + i % 4))
        self.assertEqual(link_try(p, token, ip="192.168.1.100")[0], 429)                 # that address waits
        self.assertEqual(link_try(p, token, ip="192.168.1.50")[0], 200)                  # the real screen doesn't
        for bad in (None, 5, "x" * 64):
            self.assertEqual(p.submit_link(bad, "0" * 64, "x", "192.168.1.60")[0], 403)

    def test_after_the_click_the_key_is_wrapped_and_needs_the_token(self):
        """A request made by link hands out its key only to the page holding the token, wrapped."""
        p, _ = store()
        p.set_ask_first(True)
        token = p.new_code()["token"]
        _, b = link_try(p, token)
        rid = b["request"]
        p.decide(p.requests[rid]["id"], True)
        for mac in (None, "0" * 64, pairing.hmac_hex(token, "link|" + rid), 7):         # a listener who saw rid
            self.assertEqual(p.collect(rid, mac), {"status": "expired"})
        self.assertIn(rid, p.requests, "a wrong proof doesn't use the request up")
        got = p.collect(rid, pairing.hmac_hex(token, "wait|" + rid))
        self.assertEqual(got["status"], "approved")
        self.assertNotIn("key", got)
        self.assertTrue(signs(p, unwrap(token, "1f" * 16, got["wrapped"]), got["screen"]["id"], "192.168.1.40"))
        self.assertEqual(p.collect(rid, pairing.hmac_hex(token, "wait|" + rid)), {"status": "expired"})  # once

    def test_a_full_pc_refuses_before_using_the_link(self):
        p, _ = store()
        for i in range(pairing.MAX_SCREENS):
            p.add_screen("s%d" % i)
        token = p.new_code()["token"]
        self.assertEqual(link_try(p, token)[0], 409)
        p.set_ask_first(True)                                                           # also on ask-first
        self.assertEqual(link_try(p, token)[0], 409)
        o = p.new_code()
        self.assertEqual(p.submit(o["code"], "x", "192.168.1.41")[0], 409)              # and for the code
        self.assertEqual(p.pending(), [])
        p.revoke(p.list()[0]["id"])
        self.assertEqual(p.submit(o["code"], "x", "192.168.1.41")[0], 200, "the code still works")
        p.set_ask_first(False)
        token = p.new_code()["token"]
        p.revoke(p.list()[0]["id"])
        self.assertEqual(link_try(p, token)[0], 200, "the link still works")

    def test_undo_and_dismiss(self):
        p, _ = store()
        _, b = link_try(p, p.new_code()["token"])
        _, b2 = link_try(p, p.new_code()["token"], ip="192.168.1.41", name="Tab")
        self.assertEqual([j["name"] for j in p.recent()], ["Tab", "Phone"])
        p.dismiss(b2["screen"]["id"])
        p.revoke(b["screen"]["id"])
        self.assertEqual(p.recent(), [])
        self.assertEqual([s["name"] for s in p.list()], ["Tab"])


class RateLimits(unittest.TestCase):
    def test_wrong_codes_lock_out_one_address(self):
        clock = Clock()
        p, _ = store(clock)
        code = p.new_code()["code"]
        wrong = "%06d" % ((int(code) + 1) % 10 ** 6)
        for _ in range(5):
            self.assertEqual(p.submit(wrong, "A", "10.0.0.66")[0], 403)
        st, body = p.submit(code, "A", "10.0.0.66")                       # even the right code is refused now
        self.assertEqual(st, 429)
        self.assertGreater(body["retry"], 0)
        self.assertEqual(p.submit(code, "B", "10.0.0.7")[0], 200)          # another address isn't affected
        clock.t += 601
        self.assertEqual(p.submit(wrong, "A", "10.0.0.66")[0], 403)        # lockout over

    def test_too_many_guesses_burn_the_code(self):
        p, _ = store()
        code = p.new_code()["code"]
        wrong = "%06d" % ((int(code) + 1) % 10 ** 6)
        for i in range(pairing.CODE_MAX_FAILS):
            p.submit(wrong, "A", "10.0.1.%d" % i)                           # spread over addresses
        self.assertEqual(p.submit(code, "A", "10.0.2.1")[0], 403)          # the PC must show a new code

    def test_global_limit_is_short(self):
        clock = Clock()
        p, _ = store(clock)
        for _ in range(3):                                                 # repeated: it never grows past 60 s
            for i in range(30):
                p.code_all.fail("*")
            code = p.new_code()["code"]
            self.assertEqual(p.submit(code, "A", "10.0.3.1")[0], 429)
            self.assertLessEqual(p.code_all.blocked("*"), 60)
            clock.t += 61
        self.assertEqual(p.submit(p.new_code()["code"], "A", "10.0.3.1")[0], 200)

    def test_wrong_keys_lock_out_an_address(self):
        p, _ = store()
        key, sid = pair({"pairing": p})
        for _ in range(10):
            self.assertIsNone(signs(p, "x" * 22, sid, "10.0.0.9"))
        self.assertIsNone(signs(p, key, sid, "10.0.0.9"))                  # locked, even with the right key
        self.assertIsNotNone(signs(p, key, sid, "10.0.0.10"))

    def test_lockouts_double(self):
        clock = Clock()
        lim = pairing.Limiter(2, 60, 10, 100, clock)
        for expect in (10, 20, 40, 80, 100):
            lim.fail("a")
            lim.fail("a")
            self.assertEqual(lim.blocked("a"), expect)
            clock.t += expect


class FakeKeyring:
    def __init__(self, saved=None, broken=False):
        self.saved, self.broken = saved if saved is not None else {}, broken

    def get_password(self, service, user):
        return self.saved.get((service, user))

    def set_password(self, service, user, value):
        if self.broken:
            raise RuntimeError("locked")
        self.saved[(service, user)] = value

    def delete_password(self, service, user):
        self.saved.pop((service, user), None)


class Secrets(unittest.TestCase):
    """Windows and Linux: everything in the keychain when one works. (macOS: MacKeys below.)"""

    def setUp(self):
        off = mock.patch.object(pairing._os(), "OWN_KEYS_IN_FILE", False)  # the same on a Mac host
        off.start()
        self.addCleanup(off.stop)

    def test_user_secrets_never_go_to_a_file(self):
        """No keychain -> the calendar link and API keys can't be saved; the file is never used for them."""
        d = tempfile.mkdtemp()
        s = pairing.Secrets(d, use_keyring=False)
        s.get("pepper")                                                     # the PC's own key: the private file
        for name in pairing.USER_SECRETS:
            with self.assertRaises(pairing.NoKeychain):
                s.put(name, "https://example.invalid/private-123.ics")
            self.assertIsNone(s.peek(name))
        self.assertNotIn("private-123", (Path(d) / ".secrets.json").read_text(encoding="utf-8"))
        self.assertEqual(set(json.loads((Path(d) / ".secrets.json").read_text(encoding="utf-8"))), {"pepper"})
        # one written by an older version is not read either
        (Path(d) / ".secrets.json").write_text(json.dumps({"pepper": "ab" * 32, "key_openai": "sk-old"}))
        self.assertIsNone(pairing.Secrets(d, use_keyring=False).peek("key_openai"))
        # a keychain that fails mid-way doesn't fall back to the file
        s = pairing.Secrets(d, use_keyring=False)
        s.keyring, s.where = FakeKeyring(broken=True), "keychain"
        with self.assertRaises(pairing.NoKeychain):
            s.put("calendar_url", "https://example.invalid/private-456.ics")
        self.assertNotIn("private-456", (Path(d) / ".secrets.json").read_text(encoding="utf-8"))

    def test_an_old_secrets_file_moves_into_the_keychain(self):
        d = tempfile.mkdtemp()
        f = Path(d) / ".secrets.json"
        f.write_text(json.dumps({"pepper": "ab" * 32, "admin": "old-admin", "calendar_url": "https://x.invalid/c"}))
        s = pairing.Secrets(d, use_keyring=False)
        acct = s.account
        kr = FakeKeyring({("Statspad", "admin@" + acct): "admin-in-use"})
        s.keyring, s.where = kr, "keychain"
        note = s.import_file()
        self.assertIn("Moved 3", note)
        self.assertFalse(f.exists())                                        # deleted
        self.assertEqual(kr.saved[("Statspad", "pepper@" + acct)], "ab" * 32)
        self.assertEqual(kr.saved[("Statspad", "admin@" + acct)], "admin-in-use")   # the keychain's copy wins
        self.assertEqual(s.peek("calendar_url"), "https://x.invalid/c")
        self.assertIsNone(s.import_file())                                  # nothing left to do

    def test_an_old_secrets_file_stays_without_a_keychain(self):
        d = tempfile.mkdtemp()
        f = Path(d) / ".secrets.json"
        f.write_text(json.dumps({"pepper": "ab" * 32, "key_openai": "sk-old"}))
        self.assertIn("Warning", pairing.Secrets(d, use_keyring=False).import_file())
        self.assertTrue(f.exists())
        s = pairing.Secrets(d, use_keyring=False)
        s.keyring, s.where = FakeKeyring(broken=True), "keychain"           # keychain refuses: left in place
        self.assertIn("left in place", s.import_file())
        self.assertTrue(f.exists())

    def test_a_keychain_read_error_never_makes_new_keys(self):
        """An error is not "not found". Retry, then stop; never a fresh pepper (that unpairs every screen),
        never the file instead."""
        d = tempfile.mkdtemp()

        class Flaky(FakeKeyring):
            def __init__(self, fails):
                super().__init__({})
                self.fails, self.reads = fails, 0

            def get_password(self, service, user):
                self.reads += 1
                if self.reads <= self.fails:
                    raise RuntimeError("Credential Manager busy")
                return super().get_password(service, user)
        s = pairing.Secrets(d, use_keyring=False)
        kr = Flaky(fails=99)
        s.keyring, s.where = kr, "keychain"
        with mock.patch.object(pairing.time, "sleep") as nap:
            with self.assertRaises(pairing.KeychainUnavailable) as e:
                s.get("pepper")
        self.assertEqual(kr.reads, pairing.READ_TRIES)                      # retried briefly
        self.assertEqual(nap.call_count, pairing.READ_TRIES - 1)
        self.assertIn("unpair", str(e.exception))
        self.assertEqual(kr.saved, {})                                      # nothing generated or written
        self.assertFalse((Path(d) / ".secrets.json").exists())
        self.assertIsNone(s.peek("calendar_url"))                           # user secrets: just "not set"
        # a short hiccup: the retry reads the real value
        kr2 = Flaky(fails=1)
        kr2.saved[("Statspad", "pepper@" + s.account)] = "ab" * 32
        s2 = pairing.Secrets(d, use_keyring=False)
        s2.keyring, s2.where = kr2, "keychain"
        with mock.patch.object(pairing.time, "sleep"):
            self.assertEqual(s2.get("pepper"), "ab" * 32)
        # the server refuses to start instead
        broken = pairing.Secrets(tempfile.mkdtemp(), use_keyring=False)
        broken.keyring, broken.where = Flaky(fails=99), "keychain"
        with mock.patch.object(pairing.time, "sleep"), self.assertRaises(pairing.KeychainUnavailable):
            server.make_app(CFG, tempfile.mkdtemp(), secret_store=broken)

    def test_file_fallback_is_stable(self):
        d = tempfile.mkdtemp()
        a = pairing.Secrets(d, use_keyring=False).get("pepper")
        self.assertEqual(pairing.Secrets(d, use_keyring=False).get("pepper"), a)
        self.assertEqual(len(a), 64)

    def test_the_file_is_on_disk_before_it_replaces_the_old_one(self):
        s = pairing.Secrets(tempfile.mkdtemp(), use_keyring=False)
        steps = []
        fsync, replace = os.fsync, os.replace
        with mock.patch.object(pairing.os, "fsync", side_effect=lambda fd: (steps.append("fsync"), fsync(fd))),                 mock.patch.object(pairing.os, "replace",
                                  side_effect=lambda a, b: (steps.append("replace"), replace(a, b))):
            s.get("pepper")
        # elsewhere than Windows the folder is synced too, after the rename
        self.assertEqual(steps, ["fsync", "replace"] + ([] if os.name == "nt" else ["fsync"]))

    def test_keychain_used_when_available(self):
        saved = {}

        class FakeKeyring:
            def get_password(self, service, user):
                return saved.get((service, user))

            def set_password(self, service, user, value):
                saved[(service, user)] = value

        d = tempfile.mkdtemp()
        s = pairing.Secrets(d, use_keyring=False)
        s.keyring, s.where = FakeKeyring(), "keychain"
        v = s.get("admin")
        [(service, user)] = saved
        self.assertEqual((service, saved[(service, user)]), ("Statspad", v))
        self.assertTrue(user.startswith("admin@"))
        self.assertFalse((Path(d) / ".secrets.json").exists())             # nothing secret in the data folder


class CountingKeyring(FakeKeyring):
    def __init__(self, saved=None):
        super().__init__(saved)
        self.calls, self.fail = [], set()

    def get_password(self, service, user):
        name = user.split("@")[0]
        self.calls.append(("get", name))
        if name in self.fail:
            raise RuntimeError("denied")
        return super().get_password(service, user)

    def set_password(self, service, user, value):
        self.calls.append(("set", user.split("@")[0]))
        super().set_password(service, user, value)

    def delete_password(self, service, user):
        self.calls.append(("delete", user.split("@")[0]))
        super().delete_password(service, user)


MCP = "s0123456789abcdef:" + "Ab3-_" * 4 + "xy"                             # as add_screen() and key_of() make them
MCP2 = "sfedcba9876543210:" + "z" * 22


class MacKeys(unittest.TestCase):
    """macOS: the PC's own keys live in the private file; the keychain holds only what the user typed in."""
    OWN = ("pepper", "admin", "mcp")

    def secrets(self, d, kr, mac=True):
        s = pairing.Secrets(d, use_keyring=False)
        s.keyring, s.where, s.keys_in_file = kr, "keychain", mac
        return s

    def in_file(self, d):
        return json.loads((Path(d) / ".secrets.json").read_text(encoding="utf-8"))

    def old_install(self, d):
        """What 0.9.1 left: the three keys in the keychain."""
        kr = CountingKeyring()
        acct = pairing.Secrets(d, use_keyring=False).account
        for name, value in (("pepper", "ab" * 32), ("admin", "cd" * 32), ("mcp", MCP)):
            kr.saved[("Statspad", "%s@%s" % (name, acct))] = value
        return kr

    def test_a_damaged_key_in_the_file_stops_the_start_and_is_never_replaced(self):
        for name in ("pepper", "admin"):
            for bad in (None, "", "abc", "zz" * 32, "ab" * 32 + "\n", 7):
                d = tempfile.mkdtemp()
                f = Path(d) / ".secrets.json"
                f.write_text(json.dumps({"pepper": "ab" * 32, "admin": "cd" * 32, name: bad}))
                before = f.read_bytes()
                kr = self.old_install(d)                                   # a good copy there changes nothing
                with self.assertRaises(pairing.KeysUnreadable, msg=(name, bad)):
                    self.secrets(d, kr).get(name)
                self.assertEqual((f.read_bytes(), kr.calls), (before, []), (name, bad))

    def test_a_damaged_key_in_the_keychain_is_neither_copied_nor_replaced(self):
        for name in ("pepper", "admin"):
            for bad in ("", "abc"):
                d = tempfile.mkdtemp()
                kr = self.old_install(d)
                kr.saved[("Statspad", "%s@%s" % (name, pairing.Secrets(d, use_keyring=False).account))] = bad
                with self.assertRaises(pairing.KeysUnreadable, msg=(name, bad)):
                    self.secrets(d, kr).get(name)
                self.assertFalse((Path(d) / ".secrets.json").exists(), (name, bad))
                self.assertEqual([c for c in kr.calls if c[0] != "get"], [])

    def test_a_failed_move_of_the_ai_client_key_is_not_not_set(self):
        d = tempfile.mkdtemp()
        kr = self.old_install(d)
        kr.fail = {"mcp"}
        with mock.patch.object(pairing.time, "sleep"), self.assertRaises(pairing.KeychainUnavailable):
            server.make_app(CFG, d, secret_store=self.secrets(d, kr))
        self.assertNotIn("mcp", self.in_file(d))                           # so it is tried again
        kr.fail = set()
        self.assertEqual(self.secrets(d, kr).peek("mcp"), MCP)

    def test_a_folder_others_can_still_open_gets_no_keys(self):
        for chmod in (mock.Mock(side_effect=PermissionError("denied")), mock.Mock()):     # refused, or ignored
            d = tempfile.mkdtemp()
            kr = self.old_install(d)
            with mock.patch.object(pairing, "_open_to_others", return_value=True), \
                    mock.patch.object(pairing.os, "chmod", chmod):
                s = self.secrets(d, kr)                                    # building it is fine: `purge` still works
                with self.assertRaises(pairing.KeysUnreadable):
                    s.get("pepper")
                with self.assertRaises(pairing.KeysUnreadable):
                    self.secrets(d, None).get("pepper")                    # a new install too
            self.assertEqual(os.listdir(d), [])

    def test_a_denied_chmod_on_a_folder_that_is_already_private_is_fine(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(pairing, "_open_to_others", return_value=False), \
                mock.patch.object(pairing.os, "chmod", side_effect=PermissionError("denied")):
            self.assertEqual(len(self.secrets(d, None).get("pepper")), 64)

    def test_a_keychain_that_fails_to_start_never_gets_a_new_key_made(self):
        import keyring
        from keyring.backends import fail
        broken = (mock.patch.dict(sys.modules, {"keyring": None}),                       # the import fails
                  mock.patch.object(keyring, "get_keyring", side_effect=OSError("boom")),
                  mock.patch.object(keyring, "get_keyring", return_value=fail.Keyring()))
        for how in broken:
            d = tempfile.mkdtemp()
            with mock.patch.dict(os.environ, {"STATSPAD_KEYRING": ""}), how:
                s = pairing.Secrets(d)
            s.keys_in_file = True
            for name in self.OWN:
                with self.assertRaises(pairing.KeychainUnavailable, msg=name):
                    s.peek(name) if name == "mcp" else s.get(name)
            self.assertFalse((Path(d) / ".secrets.json").exists())
            (Path(d) / ".secrets.json").write_text(json.dumps({"pepper": "ab" * 32}))
            self.assertEqual(s.get("pepper"), "ab" * 32)                   # a key already in the file needs no keychain
            with self.assertRaises(pairing.KeychainUnavailable):
                s.get("admin")

    def test_a_keychain_turned_off_on_purpose_still_gets_new_keys(self):
        for env, use in (("off", True), ("", False)):
            with mock.patch.dict(os.environ, {"STATSPAD_KEYRING": env}):
                s = pairing.Secrets(tempfile.mkdtemp(), use_keyring=use)
            s.keys_in_file = True
            self.assertEqual(len(s.get("pepper")), 64)
            self.assertIsNone(s.peek("mcp"))

    def test_an_ai_client_key_that_could_never_sign_in_is_refused(self):
        sid, key = MCP.split(":")
        for bad in (sid + ":k", sid + ":" + key[:-1], sid + ":" + key + "a", sid + ":" + key[:-1] + "=",
                    "s1:" + key, sid.upper() + ":" + key, sid + key, MCP + "\n", None, 7):
            d = tempfile.mkdtemp()
            f = Path(d) / ".secrets.json"
            f.write_text(json.dumps({"pepper": "ab" * 32, "admin": "cd" * 32, "mcp": bad}))
            before = f.read_bytes()
            with self.assertRaises(pairing.KeysUnreadable, msg=bad):
                server.make_app(CFG, d, secret_store=self.secrets(d, CountingKeyring()))
            self.assertEqual(f.read_bytes(), before, bad)
        d = tempfile.mkdtemp()
        kr = self.old_install(d)
        kr.saved[("Statspad", "mcp@%s" % pairing.Secrets(d, use_keyring=False).account)] = sid + ":k"
        with self.assertRaises(pairing.KeysUnreadable):
            server.make_app(CFG, d, secret_store=self.secrets(d, kr))
        self.assertNotIn("mcp", self.in_file(d))

    def test_what_statspad_pairs_is_what_it_accepts(self):
        p = pairing.Pairing(tempfile.mkdtemp(), pairing.Secrets(tempfile.mkdtemp(), use_keyring=False))
        key, s = p.add_screen("AI", ["view"], "127.0.0.1", kind="mcp")
        self.assertTrue(pairing._usable_key("mcp", "%s:%s" % (s["id"], key)))

    def test_only_macos_keeps_its_own_keys_in_the_file(self):
        from statspad.platform import demo, macos, other, windows
        self.assertEqual([m.OWN_KEYS_IN_FILE for m in (macos, windows, other, demo)], [True, False, False, False])

    def test_with_the_keys_in_the_file_the_keychain_is_never_touched(self):
        d = tempfile.mkdtemp()
        (Path(d) / ".secrets.json").write_text(json.dumps({"pepper": "ab" * 32, "admin": "cd" * 32, "mcp": MCP}))
        kr = CountingKeyring()
        s = self.secrets(d, kr)
        self.assertIsNone(s.import_file())                                 # the file is not moved away
        self.assertEqual((s.get("pepper"), s.get("admin"), s.peek("mcp")), ("ab" * 32, "cd" * 32, MCP))
        s.put("mcp", MCP2)
        s.drop("mcp")
        self.assertIsNone(self.secrets(d, kr).peek("mcp"))
        self.assertEqual(kr.calls, [])

    def test_a_new_install_makes_its_keys_in_the_file_only(self):
        d = tempfile.mkdtemp()
        kr = CountingKeyring()
        s = self.secrets(d, kr)
        pepper, admin = s.get("pepper"), s.get("admin")
        self.assertIsNone(s.peek("mcp"))
        self.assertEqual(kr.calls, [("get", n) for n in self.OWN])         # looked for an older copy, once each
        self.assertEqual(self.in_file(d), {"pepper": pepper, "admin": admin, "mcp": ""})
        again = self.secrets(d, kr)                                        # the next process asks nothing
        self.assertEqual((again.get("pepper"), again.get("admin"), again.peek("mcp")), (pepper, admin, None))
        self.assertEqual(len(kr.calls), 3)

    def test_the_move_keeps_the_pepper_so_screens_stay_paired(self):
        d = tempfile.mkdtemp()
        kr = CountingKeyring()
        before = pairing.Pairing(d, self.secrets(d, kr, mac=False), clock=Clock())
        key, sid = pair({"pairing": before})
        old = dict(kr.saved)
        kr.calls.clear()
        after = pairing.Pairing(d, self.secrets(d, kr), clock=Clock())
        self.assertIsNotNone(signs(after, key, sid, "10.0.0.2"))
        self.assertEqual(kr.saved, old)                                    # the old entry is left alone
        self.assertEqual(kr.calls, [("get", "pepper")])
        again = pairing.Pairing(d, self.secrets(d, kr), clock=Clock())
        self.assertIsNotNone(signs(again, key, sid, "10.0.0.2"))
        self.assertEqual(len(kr.calls), 1)                                 # once, not at every start

    def test_server_start_moves_all_three(self):
        d = tempfile.mkdtemp()
        kr = self.old_install(d)
        old = dict(kr.saved)
        app = server.make_app(CFG, d, secret_store=self.secrets(d, kr))
        self.assertEqual(app["admin_key"], "cd" * 32)
        self.assertEqual(self.in_file(d), {"pepper": "ab" * 32, "admin": "cd" * 32, "mcp": MCP})
        self.assertEqual(kr.saved, old)
        self.assertEqual({c[0] for c in kr.calls}, {"get"})

    def test_an_interrupted_move_finishes_next_time_with_the_same_keys(self):
        d = tempfile.mkdtemp()
        kr = self.old_install(d)
        kr.fail = {"admin"}                                                # the person clicks Deny on the second
        (Path(d) / ".secrets.tmp").write_text("{half")                     # and a write was cut off before
        with mock.patch.object(pairing.time, "sleep"), self.assertRaises(pairing.KeychainUnavailable):
            server.make_app(CFG, d, secret_store=self.secrets(d, kr))
        self.assertEqual(self.in_file(d), {"pepper": "ab" * 32})           # no new admin key was made up
        kr.fail = set()
        kr.calls.clear()
        s = self.secrets(d, kr)
        self.assertEqual((s.get("pepper"), s.get("admin"), s.peek("mcp")), ("ab" * 32, "cd" * 32, MCP))
        self.assertEqual(kr.calls, [("get", "admin"), ("get", "mcp")])
        self.assertEqual(len(kr.saved), 3)

    def test_a_damaged_file_stops_the_start_instead_of_making_new_keys(self):
        d = tempfile.mkdtemp()
        f = Path(d) / ".secrets.json"
        for bad in ("{half", "[1]"):
            f.write_text(bad)
            s = self.secrets(d, CountingKeyring())
            with self.assertRaises(pairing.KeychainUnavailable) as e:
                s.get("pepper")
            self.assertIn("unpair", str(e.exception))
            with self.assertRaises(pairing.KeychainUnavailable):
                s.import_file()
            self.assertEqual(f.read_text(), bad)                           # left as it was

    def test_a_file_others_can_read_is_made_private_again(self):
        d = tempfile.mkdtemp()
        f = Path(d) / ".secrets.json"
        f.write_text(json.dumps({"pepper": "ab" * 32}))
        os.chmod(f, 0o644)
        with mock.patch.object(pairing.os, "chmod", wraps=os.chmod) as chmod:
            self.assertEqual(self.secrets(d, None).get("pepper"), "ab" * 32)
        self.assertIn(mock.call(f, 0o600), chmod.call_args_list)
        if os.name == "posix":
            self.assertEqual(f.stat().st_mode & 0o777, 0o600)

    def test_a_file_that_cant_be_made_private_is_refused(self):
        d = tempfile.mkdtemp()
        f = Path(d) / ".secrets.json"
        f.write_text(json.dumps({"pepper": "ab" * 32}))
        os.chmod(f, 0o644)
        with mock.patch.object(pairing.os, "chmod", side_effect=PermissionError):
            with self.assertRaises(pairing.KeychainUnavailable):
                self.secrets(d, None).get("pepper")

    def test_the_data_folder_is_the_owners_alone(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(pairing.os, "chmod", wraps=os.chmod) as chmod:
            self.secrets(d, None).get("pepper")
        self.assertIn(mock.call(Path(d), 0o700), chmod.call_args_list)
        if os.name == "posix":
            self.assertEqual(os.stat(d).st_mode & 0o777, 0o700)
            self.assertEqual((Path(d) / ".secrets.json").stat().st_mode & 0o777, 0o600)

    def test_what_the_user_typed_is_read_once_per_process(self):
        d = tempfile.mkdtemp()
        kr = CountingKeyring()
        s = self.secrets(d, kr)
        kr.saved[("Statspad", "key_openai@" + s.account)] = "sk-one"
        for _ in range(3):
            self.assertEqual(s.peek("key_openai"), "sk-one")
            self.assertIsNone(s.peek("key_anthropic"))                     # "not set" is remembered too
            self.assertIsNone(s.peek("calendar_url"))
        self.assertEqual(sorted(kr.calls), [("get", "calendar_url"), ("get", "key_anthropic"), ("get", "key_openai")])
        s.put("calendar_url", "https://x.invalid/c")                       # saving replaces the remembered answer
        self.assertEqual(s.peek("calendar_url"), "https://x.invalid/c")

    def test_a_failed_read_is_not_remembered_as_not_set(self):
        kr = CountingKeyring()
        s = self.secrets(tempfile.mkdtemp(), kr)
        kr.saved[("Statspad", "key_openai@" + s.account)] = "sk-one"
        kr.fail = {"key_openai"}
        with mock.patch.object(pairing.time, "sleep"):
            self.assertIsNone(s.peek("key_openai"))
        kr.fail = set()
        self.assertEqual(s.peek("key_openai"), "sk-one")

    def test_what_the_user_typed_never_falls_back_to_the_file(self):
        d = tempfile.mkdtemp()
        s = self.secrets(d, FakeKeyring(broken=True))                      # the keychain refuses to save
        s.get("pepper")
        for name in pairing.USER_SECRETS:
            s.keyring, s.where = FakeKeyring(broken=True), "keychain"
            with self.assertRaises(pairing.NoKeychain):
                s.put(name, "private-789")
        for name in pairing.USER_SECRETS:                                  # and with no keychain at all
            with self.assertRaises(pairing.NoKeychain):
                s.put(name, "private-789")
            self.assertIsNone(s.peek(name))
        self.assertEqual(set(self.in_file(d)), {"pepper"})
        self.assertNotIn("private-789", (Path(d) / ".secrets.json").read_text(encoding="utf-8"))

    def test_an_old_file_gives_the_keychain_only_what_the_user_typed(self):
        d = tempfile.mkdtemp()
        (Path(d) / ".secrets.json").write_text(json.dumps({"pepper": "ab" * 32, "key_openai": "sk-old"}))
        kr = CountingKeyring()
        s = self.secrets(d, kr)
        self.assertIn("Moved 1", s.import_file())
        self.assertEqual(self.in_file(d), {"pepper": "ab" * 32})
        self.assertEqual(s.peek("key_openai"), "sk-old")
        self.assertNotIn("pepper", [c[1] for c in kr.calls])

    def test_purge_still_removes_the_old_keychain_entries(self):
        d = tempfile.mkdtemp()
        kr = self.old_install(d)
        gone, problems = self.secrets(d, kr).forget_all()
        self.assertEqual((sorted(gone), problems, kr.saved), (["admin", "mcp", "pepper"], [], {}))


def mocked(app, path="/", method="GET", remote="192.168.1.20", headers=None):
    transport = mock.Mock()
    transport.get_extra_info.side_effect = lambda k, d=None: (remote, 5555) if k == "peername" else d
    h = {"Host": "192.168.1.2:8790"}
    h.update(headers or {})
    return make_mocked_request(method, path, headers=h, app=app, transport=transport)


class Guard(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = server.make_app(CFG, tempfile.mkdtemp())

    async def through(self, **kw):
        async def ok(req):
            return web.Response(text="ok")
        r = await access.guard(mocked(self.app, **kw), ok)
        return r.status

    async def test_lan_only(self):
        for ip in ("192.168.1.20", "10.1.2.3", "172.16.0.9", "127.0.0.1", "::1", "fe80::1", "100.100.1.1",
                   "::ffff:192.168.1.20"):
            self.assertEqual(await self.through(remote=ip), 200, ip)
        for ip in ("8.8.8.8", "1.1.1.1", "2001:4860::8888", "::ffff:8.8.8.8"):
            self.assertEqual(await self.through(remote=ip), 403, ip)
        self.app["cfg"]["allow_public"] = True
        self.assertEqual(await self.through(remote="8.8.8.8"), 200)

    async def test_host_names(self):
        for h in ("192.168.1.2:8790", "localhost:8790", "[fe80::1]:8790", self.app["mdns_host"] + ":8790"):
            self.assertEqual(await self.through(headers={"Host": h}), 200, h)
        for h in ("evil.example:8790", "statspad.evil.example", "attacker.local:8790"):
            self.assertEqual(await self.through(headers={"Host": h}), 403, h)

    async def test_origin_must_match_for_ws_and_changes(self):
        good = {"Origin": "http://192.168.1.2:8790"}
        bad = {"Origin": "http://evil.example"}
        self.assertEqual(await self.through(path="/ws", headers=good), 200)
        self.assertEqual(await self.through(path="/ws", headers=bad), 403)
        self.assertEqual(await self.through(path="/pair", method="POST", headers=bad), 403)
        self.assertEqual(await self.through(path="/pair", method="POST", headers={"Origin": "null"}), 403)
        self.assertEqual(await self.through(path="/hello", headers=bad), 200)        # public, read-only


class OverHttp(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp()
        self.app = server.make_app(dict(CFG, token="old-shared-token"), self.dir)
        self.fired = []
        self.app["actions"]["mute"]["run"] = lambda: self.fired.append(1)
        self.c = TestClient(TestServer(self.app))
        await self.c.start_server()
        self.admin = {"X-Statspad-Admin": self.app["admin_key"]}

    async def asyncTearDown(self):
        await self.c.close()

    async def test_hello_is_public_and_has_no_secrets(self):
        port = self.c.server.port
        r = await self.c.get("/hello", headers={"Origin": "http://192.168.1.77:%d" % port})
        self.assertEqual(r.headers["Access-Control-Allow-Origin"], "http://192.168.1.77:%d" % port)   # the ladder
        b = await r.json()
        self.assertEqual((b["app"], b["id"]), ("statspad", self.app["pairing"].device["id"]))
        self.assertTrue(b["host"].endswith(".local"))
        self.assertIn("caps", b)
        text = json.dumps(b)
        for secret in (self.app["admin_key"], self.app["pairing"].secrets.get("pepper"), "old-shared-token"):
            self.assertNotIn(secret, text)

    async def test_hello_tells_other_sites_nothing(self):
        port = self.c.server.port
        for origin in ("http://evil.example", "https://192.168.1.77:%d" % port, "http://192.168.1.77:1",
                       "http://8.8.8.8:%d" % port, "http://[2001:4860::8888]:%d" % port):   # public IPs
            r = await self.c.get("/hello", headers={"Origin": origin})
            self.assertNotIn("Access-Control-Allow-Origin", r.headers, origin)
            self.assertEqual(set(await r.json()), {"app", "v"}, origin)   # no id, name, addresses

    async def test_hello_answers_a_screen_left_on_another_statspad_port(self):
        """The PC moved (statspad/ports.py): a page saved on 8790-8799 or on a port this PC moved away from may
        still ask where it went. Other ports, 8765 and public addresses read nothing."""
        self.app["cfg"]["old_ports"] = [51234]
        for origin in ("http://192.168.1.77:8790", "http://192.168.1.77:8799", "http://pc.local:8793",
                       "http://192.168.1.77:51234"):
            r = await self.c.get("/hello", headers={"Origin": origin})
            self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), origin)
        for origin in ("http://192.168.1.77:8765", "http://192.168.1.77:8800", "http://192.168.1.77:8080",
                       "http://8.8.8.8:8791"):
            r = await self.c.get("/hello", headers={"Origin": origin})
            self.assertNotIn("Access-Control-Allow-Origin", r.headers, origin)
            self.assertEqual(set(await r.json()), {"app", "v"}, origin)

    async def test_hello_proves_the_pc_only_for_its_own_address(self):
        key, sid = pair(self.app)
        port, n = self.c.server.port, "f" * 32
        pk = pairing.hmac_hex(key, "proof")
        b = await (await self.c.get("/hello?s=%s&n=%s" % (sid, n))).json()  # asked as 127.0.0.1, from this PC
        self.assertEqual(b["proof"], pairing.hmac_hex(pk, "%s|127.0.0.1|%d" % (n, port)))
        # a LAN device relaying a screen's question with its own address (or loopback) as Host gets no proof
        relay = server.make_app(CFG, self.dir)
        relay["rt"]["port"] = 8790                                         # as main() sets it at start
        for host, remote in (("192.168.1.66:8790", "192.168.1.66"), ("127.0.0.1:8790", "192.168.1.66")):
            req = mocked(relay, "/hello?s=%s&n=%s" % (sid, n), remote=remote, headers={"Host": host})
            body = json.loads((await access.hello_http(req)).text)
            self.assertNotIn("proof", body, host)
        with mock.patch.object(access, "lan_ipv4", return_value=["192.168.1.2"]):  # its own LAN address: yes
            req = mocked(relay, "/hello?s=%s&n=%s" % (sid, n), remote="192.168.1.66", headers={"Host": "192.168.1.2:8790"})
            body = json.loads((await access.hello_http(req)).text)
        self.assertEqual(body["proof"], pairing.hmac_hex(pk, "%s|192.168.1.2|8790" % n))
        b = await (await self.c.get("/hello?s=s0000000000000000&n=%s" % n)).json()
        self.assertNotIn("proof", b)                                       # unknown screen: nothing

    async def test_hello_proves_the_admin_key_to_the_cli_for_its_own_address_and_port(self):
        port, n = self.c.server.port, "e" * 32
        want = pairing.hmac_hex(pairing.proof_key(self.app["admin_key"]), "admin|%s|127.0.0.1|%d" % (n, port))
        self.assertEqual((await (await self.c.get("/hello?a=" + n)).json())["admin_proof"], want)
        self.assertNotIn("admin_proof", await (await self.c.get("/hello")).json())
        self.assertNotIn("admin_proof", await (await self.c.get("/hello?a=zz")).json())      # not a nonce
        b = await (await self.c.get("/hello?a=" + n, headers={"Host": "127.0.0.1:%d" % (port + 1)})).json()
        self.assertNotIn("admin_proof", b)                                  # another port: nothing signed

    async def test_no_proof_for_another_port(self):
        # two Statspads on one PC share every address. Each signs only for its own port, never for a port
        # the client wrote in the Host header (a Host without a port means 80).
        key, sid = pair(self.app)
        port, n = self.c.server.port, "f" * 32
        for host in ("127.0.0.1:%d" % (port + 1), "127.0.0.1", "localhost:%d" % (port + 1)):
            b = await (await self.c.get("/hello?s=%s&n=%s" % (sid, n), headers={"Host": host})).json()
            self.assertNotIn("proof", b, host)
            ws = await self.c.ws_connect("/ws?s=%s&c=%s" % (sid, n), headers={"Host": host})
            self.assertNotIn("proof", await ws.receive_json(timeout=5), host)
            await ws.close()
        b = await (await self.c.get("/hello?s=%s&n=%s" % (sid, n), headers={"Host": "127.0.0.1:%d" % port})).json()
        self.assertIn("proof", b)                                          # its own port: yes
        relay = server.make_app(CFG, self.dir)
        relay["rt"]["port"] = 8790
        with mock.patch.object(access, "lan_ipv4", return_value=["192.168.1.2"]):
            for host, want in (("192.168.1.2:8791", False), ("192.168.1.2", False), ("192.168.1.2:8790", True)):
                req = mocked(relay, "/hello?s=%s&n=%s" % (sid, n), remote="192.168.1.66", headers={"Host": host})
                self.assertEqual("proof" in json.loads((await access.hello_http(req)).text), want, host)
        unknown = server.make_app(CFG, self.dir)                           # port unknown: no proof at all
        req = mocked(unknown, "/hello?s=%s&n=%s" % (sid, n), remote="192.168.1.66", headers={"Host": "192.168.1.2:8790"})
        with mock.patch.object(access, "lan_ipv4", return_value=["192.168.1.2"]):
            self.assertNotIn("proof", json.loads((await access.hello_http(req)).text))

    async def test_the_challenge_proves_the_pc_on_the_same_connection(self):
        # the /hello check and the WebSocket can reach different processes when another Statspad takes
        # the old address. The challenge itself carries the proof for the page's nonce, so the page answers (and
        # forgets its key on "unpaired") only on a socket that proved it is its PC.
        key, sid = pair(self.app)
        port, c = self.c.server.port, "c" * 32
        ws = await self.c.ws_connect("/ws?s=%s&c=%s" % (sid, c))
        m = await ws.receive_json(timeout=5)
        self.assertEqual(m["type"], "challenge")
        self.assertEqual(m["id"], self.app["pairing"].device["id"])
        self.assertEqual(m["proof"], pairing.hmac_hex(pairing.hmac_hex(key, "proof"), "%s|127.0.0.1|%d" % (c, port)))
        await ws.close()
        other = TestClient(TestServer(server.make_app(CFG, tempfile.mkdtemp())))   # a second PC: knows no screen
        await other.start_server()
        try:
            for path in ("/ws?s=%s&c=%s" % (sid, c), "/ws?s=%s&c=short" % sid, "/ws"):
                ws = await other.ws_connect(path)
                m = await ws.receive_json(timeout=5)
                self.assertEqual(m["type"], "challenge", path)
                self.assertNotIn("proof", m, path)
                await ws.close()
        finally:
            await other.close()
        relay = server.make_app(CFG, self.dir)                             # same PC, asked as loopback from the LAN
        req = mocked(relay, "/ws?s=%s&c=%s" % (sid, c), remote="192.168.1.66", headers={"Host": "127.0.0.1:8790"})
        sent = []

        class WS:
            closed = False

            async def send_json(self, m):
                sent.append(m)

            async def receive(self, timeout=None):
                raise asyncio.TimeoutError

            async def close(self, code=None):
                self.closed = True
        self.assertIsNone(await access.sign_in(relay, WS(), req))
        self.assertNotIn("proof", sent[0])

    @WINDOWS_FEATURES
    async def test_clipboard_and_chat_reach_only_screens_allowed_to_see_them(self):
        self.enterContext(able("clipboard", "assistant"))
        viewer = await signed_in(self.c, perms=["view"])
        full = await signed_in(self.c, perms=ALL)
        await server.publish(self.app, {"type": "clipboard", "on": True, "text": "secret copied text"})
        await server.broadcast(self.app, json.dumps({"type": "chat_user", "text": "what did I say"}))
        await server.broadcast(self.app, json.dumps({"type": "stats", "mark": 1}))

        async def seen(ws):
            got = []
            while True:
                m = await ws.receive_json(timeout=5)
                got.append(m["type"])
                if m.get("mark"):
                    return got
        self.assertFalse({"clipboard", "chat_user"} & set(await seen(viewer)))
        self.assertTrue({"clipboard", "chat_user"} <= set(await seen(full)))
        late = await signed_in(self.c, perms=["view", "media"])            # the replay on connect is filtered too
        got = []
        while True:
            m = await late.receive_json(timeout=5)
            got.append(m["type"])
            if m["type"] == "todo":
                break
        self.assertNotIn("clipboard", got)
        self.assertNotIn("chat_history", got)
        for ws in (viewer, full, late):
            await ws.close()

    @WINDOWS_FEATURES
    async def test_pairing_over_http_with_pc_approval(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual((await self.c.post("/pc/api/pair/start")).status, 403)           # no admin key
            start = await (await self.c.post("/pc/api/pair/start", headers=self.admin)).json()
            self.assertTrue(start["urls"][0].endswith("/p"))                                   # to type the code in
            self.assertNotIn(start["code"], json.dumps(start["urls"]))
            self.assertRegex(start["link"], r"^http://[^/]+/p#t=[A-Za-z0-9_-]{22}(&a=[0-9.,]+)?&n=[a-z0-9-]+\.local"
                                            r"&id=[0-9a-f]{16}$")                             # token in the fragment
            r = await self.c.post("/pair", json={"code": start["code"], "name": "Desk iPad"})
            rid = (await r.json())["request"]
            self.assertEqual((await (await self.c.post("/pair/wait", json={"request": rid})).json())["status"],
                             "pending")
            [q] = (await (await self.c.get("/pc/api/pair/pending", headers=self.admin)).json())["pending"]
            r = await self.c.post("/pc/api/pair/decide", headers=self.admin,
                                  json={"id": q["id"], "approve": True, "perms": ["view", "macros"]})
            self.assertEqual((await r.json())["screen"]["perms"], ["view", "macros"])
            got = await (await self.c.post("/pair/wait", json={"request": rid})).json()
            key = Key(got["key"])
            key.sid = got["screen"]["id"]
            ws = await signed_in(self.c, key=key)
            await ws.send_json({"action": "mute"})
            while (m := await ws.receive_json(timeout=5))["type"] != "result":
                pass
            self.assertTrue(m["ok"])
            await ws.close()
        self.assertNotIn(key, out.getvalue())                                                 # never logged
        self.assertEqual(self.fired, [1])

    async def test_pairing_by_link_over_http(self):
        """Part D: the QR's link pairs in one tap; the token and the key never cross the network in the clear."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(access, "link_from_pc", return_value=False):
            n = "ab" * 16
            # before setup, with no owner yet, the first screen would be the owner: that one needs the click
            start = await (await self.c.post("/pc/api/pair/start", headers=self.admin)).json()
            token = start["link"].split("#t=")[1].split("&")[0]
            r = await self.c.post("/pair/link", json={"n": n, "m": pairing.hmac_hex(token, "link|" + n)})
            self.assertEqual((await r.json())["status"], "pending")
            self.app["onboard"].state.done = True
            start = await (await self.c.post("/pc/api/pair/start", headers=self.admin)).json()
            token = start["link"].split("#t=")[1].split("&")[0]
            r = await self.c.post("/pair/link", json={"n": n, "m": pairing.hmac_hex(token, "link|" + n),
                                                      "name": "Kitchen phone"})
            self.assertEqual(r.status, 200)
            raw = await r.text()
            b = json.loads(raw)
            self.assertEqual((b["status"], b["screen"]["perms"]), ("approved", ["view", "media"]))
            self.assertNotIn(token, raw)
            pad = bytes.fromhex(pairing.hmac_hex(token, "wrap|" + n))
            key = Key(bytes(a ^ c for a, c in zip(bytes.fromhex(b["wrapped"]), pad)).decode())
            self.assertNotIn(str(key), raw)                                             # wrapped, never plain
            key.sid = b["screen"]["id"]
            ws = await signed_in(self.c, key=key)
            await ws.close()
            pend = await (await self.c.get("/pc/api/pair/pending", headers=self.admin)).json()
            self.assertEqual([(j["id"], j["name"]) for j in pend["joined"]], [(key.sid, "Kitchen phone")])
            # used once: the same proof again, and the code made with it, are refused
            r = await self.c.post("/pair/link", json={"n": n, "m": pairing.hmac_hex(token, "link|" + n)})
            self.assertEqual((r.status, (await r.json())["error"]), (403, "used"))
            r = await self.c.post("/pair", json={"code": start["code"], "name": "x"})
            self.assertEqual(r.status, 403)
            # Undo unpairs it
            r = await self.c.post("/pc/api/pair/dismiss", headers=self.admin, json={"id": key.sid, "undo": True})
            self.assertEqual((await r.json())["joined"], [])
            self.assertNotIn(key.sid, [s["id"] for s in self.app["pairing"].list()])
        self.assertNotIn(token, out.getvalue())
        self.assertIn("Kitchen phone", out.getvalue())

    async def test_pair_link_refused_from_this_pc(self):
        """The PC's own browser can't make itself a screen by opening the link."""
        start = await (await self.c.post("/pc/api/pair/start", headers=self.admin)).json()
        token, n = start["link"].split("#t=")[1].split("&")[0], "cd" * 16
        r = await self.c.post("/pair/link", json={"n": n, "m": pairing.hmac_hex(token, "link|" + n)})
        self.assertEqual((r.status, (await r.json())["error"]), (403, "pc"))
        self.assertEqual(self.app["pairing"].list(), [])

    async def test_admin_api_refuses_a_wrong_key(self):
        r = await self.c.get("/pc/api/screens", headers={"X-Statspad-Admin": "guess"})
        self.assertEqual(r.status, 403)

    async def test_legacy_token_is_not_trusted(self):
        s = await (await self.c.get("/pc/api/screens", headers=self.admin)).json()
        self.assertTrue(s["legacy_token"])
        ws = await self.c.ws_connect("/ws")
        await ws.receive_json(timeout=5)                                     # the challenge
        await ws.send_json({"type": "auth", "key": "old-shared-token"})
        m = await ws.receive_json(timeout=5)
        self.assertEqual((m["ok"], m["error"], m["legacy"]), (False, "unpaired", True))
        r = await self.c.ws_connect("/ws?token=old-shared-token")
        await r.receive_json(timeout=5)
        await r.send_json({"type": "ping"})
        self.assertFalse((await r.receive_json(timeout=5))["ok"])

    async def test_no_sign_in_no_data(self):
        ws = await self.c.ws_connect("/ws")
        self.assertEqual((await ws.receive_json(timeout=5))["type"], "challenge")
        m = await ws.receive_json(timeout=access.AUTH_WAIT + 2)              # nothing sent: timed out
        self.assertEqual((m["type"], m["ok"]), ("auth", False))
        self.assertNotIn(ws, self.app["clients"])

    async def test_every_message_type_checks_its_permission(self):
        for perm in pairing.PERMS:
            types = [t for t, need in access.MSG_PERM.items() if need == perm]
            if perm == "view":
                continue                                    # every screen has view
            ws = await signed_in(self.c, perms=[p for p in ALL if p != perm])
            for t in types:
                msg = {"action": "mute", "op": "on", "value": 10}
                if t is not None:
                    msg["type"] = t
                await ws.send_json(msg)
                while (m := await ws.receive_json(timeout=5))["type"] != "result":
                    pass
                self.assertEqual((m["error"], m["need"]), ("not allowed", perm), t)
            await ws.close()
        self.assertEqual(self.fired, [])

    @WINDOWS_FEATURES
    async def test_auth_and_unknown_types_after_sign_in_are_refused(self):
        """{"type": "auth", "action": ...} used to need nothing and fall through to the buttons."""
        viewer = await signed_in(self.c, perms=["view"])
        full = await signed_in(self.c, perms=ALL)
        for ws in (viewer, full):
            for t in ("auth", "action", "bogus", ["list"], 7, ""):
                await ws.send_json({"type": t, "action": "mute", "sid": "x", "mac": "y"})
                while (m := await ws.receive_json(timeout=5))["type"] != "result":
                    pass
                self.assertEqual((m["ok"], m["error"]), (False, "unknown message"), t)
        self.assertEqual(self.fired, [])
        await full.send_json({"action": "mute"})                           # a real button press still works
        while (m := await full.receive_json(timeout=5))["type"] != "result":
            pass
        self.assertTrue(m["ok"])
        self.assertEqual(self.fired, [1])
        for ws in (viewer, full):
            await ws.close()

    def test_message_table_lists_exactly_the_types_handle_dispatches(self):
        # Read server.py and find handle() by name. Not inspect.getsource(server.handle): that slices the file at the
        # line numbers recorded when the module was imported, so a server.py edited during a long run (or a stale
        # linecache) hands it some other block of code, the one-off failure seen once.
        import ast
        src = Path(server.__file__).read_text(encoding="utf-8")
        funcs = [n for n in ast.parse(src).body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "handle"]
        self.assertEqual(len(funcs), 1)
        tree = funcs[0]
        handled = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "t":
                for op, right in zip(node.ops, node.comparators):
                    if isinstance(op, ast.Eq) and isinstance(right, ast.Constant):
                        handled.add(right.value)
                    elif isinstance(op, ast.In) and isinstance(right, ast.Name) and right.id == "PC_TYPES":
                        handled |= set(server.PC_TYPES)
                    elif isinstance(op, ast.Is) and isinstance(right, ast.Constant) and right.value is None:
                        handled.add(None)
        self.assertIn(None, handled)
        self.assertEqual(handled, set(access.MSG_PERM))
        self.assertNotIn("auth", access.MSG_PERM)

    def test_push_table_lists_every_type_the_server_pushes(self):
        """Every "type" the server code writes is either in OUT_PERM or a direct reply to the one screen that asked
        (never published or broadcast)."""
        import re
        direct = {"result", "pong", "hello", "auth", "challenge", "revoked", "chart", "geocode", "handoff"}
        src = ""
        for name in ("server", "media", "remote", "todo", "access"):
            src += (Path(server.__file__).parent / (name + ".py")).read_text(encoding="utf-8")
        found = set(re.findall(r'"type"\s*:\s*"([a-z_]+)"', src)) | set(re.findall(r'\btype="([a-z_]+)"', src))
        self.assertEqual(found - direct - set(access.OUT_PERM), set())
        self.assertFalse(direct & set(access.OUT_PERM))
        self.assertTrue({"weather", "audio", "calendar", "stats"} <= set(access.OUT_PERM))

    async def test_unlisted_push_reaches_no_one_and_listed_ones_reach_view(self):
        self.enterContext(able("volume"))
        viewer = await signed_in(self.c, perms=["view"])
        full = await signed_in(self.c, perms=ALL)
        await server.publish(self.app, {"type": "new_secret_thing", "text": "x"})
        await server.publish(self.app, {"temp": 20, "type": "weather"})     # type not first: publish fixes that
        await server.publish(self.app, {"volume": 5, "type": "audio"})
        await server.broadcast(self.app, json.dumps({"type": "stats", "mark": 1}))
        for ws in (viewer, full):
            got = []
            while not (m := await ws.receive_json(timeout=5)).get("mark"):
                got.append(m["type"])
            self.assertNotIn("new_secret_thing", got)
            self.assertTrue({"weather", "audio"} <= set(got), got)
            await ws.close()
        self.assertFalse(access.may_receive(self.app, viewer, '{"text":"no type"}'))

    @WINDOWS_FEATURES
    async def test_assistant_buttons_need_macros(self):
        ws = await signed_in(self.c, perms=["view"])
        r = await server.run_marker(self.app, "run", "mute", access.allows(self.app, ws, "macros"))
        self.assertEqual((r["ok"], r["error"]), (False, "not allowed on this screen"))
        self.assertEqual(self.fired, [])
        await ws.close()

    async def test_a_screens_statsy_todo_is_tagged_with_the_screen_not_pc(self):
        from statspad import todo
        ws = await signed_in(self.c, perms=["view"])
        await server.run_marker(self.app, "todo", "from a screen", False, access.sender(self.app, ws))
        await server.run_marker(self.app, "todo", "from the pc")                   # the PC's own mic: "pc"
        by = {i["text"]: i["by"] for i in self.app["todo"].view()["items"]}
        self.assertEqual(by, {"from a screen": "screen", "from the pc": "pc"})
        self.assertFalse(todo.trusted({"by": by["from a screen"]}))
        await ws.close()

    async def test_media_routes_need_a_live_ticket(self):
        ws = await signed_in(self.c)
        for route in ("/art?k=1", "/winicon?id=1", "/tts?id=silence"):
            self.assertEqual((await self.c.get(route + "&t=nope")).status, 401, route)
        self.assertEqual((await self.c.get("/tts?id=silence&t=" + ws.ticket)).status, 200)
        await ws.close()

    async def test_view_only_screen_reads_and_keeps_todos_but_no_settings_or_assistant(self):
        ws = await signed_in(self.c, perms=["view"])

        async def answer(msg, want):
            await ws.send_json(msg)
            while (m := await ws.receive_json(timeout=5))["type"] not in (want, "result"):
                pass
            return m
        m = await answer({"type": "todo", "op": "add", "text": "milk"}, "todo")
        self.assertEqual(m["type"], "todo")                                  # to-dos are part of view
        for t, need in (("settings", "admin"), ("geocode", "admin"), ("ask", "assistant"), ("voice", "assistant"),
                        ("conv", "assistant"), ("mics", "assistant"), ("usage_refresh", "assistant")):
            m = await answer({"type": t, "patch": {"theme": "dark"}, "q": "Paris", "text": "hi", "op": "start"}, "-")
            self.assertEqual((m["error"], m["need"]), ("not allowed", need), t)
        self.assertNotEqual(self.app["settings"].get("theme"), "dark")
        r = await self.c.get("/tts?id=nope&t=" + ws.ticket)
        self.assertEqual(r.status, 401)                                     # spoken replies need assistant
        self.assertEqual((await self.c.get("/tts?id=silence&t=" + ws.ticket)).status, 200)
        await ws.close()

    def test_new_screens_get_neither_assistant_nor_admin(self):
        self.assertEqual(pairing.DEFAULT_PERMS, ("view", "media"))

    async def test_revoke_kicks_a_live_session_and_locks_the_key(self):
        key, sid = pair(self.app)
        ws = await signed_in(self.c, key=key)
        ticket = ws.ticket
        r = await self.c.post("/pc/api/screens/revoke", headers=self.admin, json={"id": sid})
        self.assertEqual(r.status, 200)
        got = []
        while True:
            m = await ws.receive(timeout=5)
            if m.type != web.WSMsgType.TEXT:
                break
            got.append(json.loads(m.data)["type"])
        self.assertIn("revoked", got)
        self.assertEqual(ws.close_code, 4403)
        self.assertEqual((await self.c.get("/tts?id=silence&t=" + ticket)).status, 401)
        again = await self.c.ws_connect("/ws")
        self.assertEqual((await answer(again, key, sid))["error"], "unpaired")

    async def test_permission_change_applies_to_the_next_message(self):
        key, sid = pair(self.app, perms=["view", "macros"])
        ws = await signed_in(self.c, key=key)
        await self.c.post("/pc/api/screens/perms", headers=self.admin, json={"id": sid, "perms": ["view"]})
        await ws.send_json({"action": "mute"})
        while (m := await ws.receive_json(timeout=5))["type"] != "result":
            pass
        self.assertEqual(m["error"], "not allowed")
        await ws.close()

    async def test_screens_list_and_rename(self):
        key, sid = pair(self.app, name="Old")
        ws = await signed_in(self.c, key=key)
        await self.c.post("/pc/api/screens/rename", headers=self.admin, json={"id": sid, "name": "Hall"})
        s = await (await self.c.get("/pc/api/screens", headers=self.admin)).json()
        self.assertEqual([(x["id"], x["name"]) for x in s["screens"]], [(sid, "Hall")])
        self.assertEqual(s["online"], [sid])
        self.assertNotIn("hash", json.dumps(s))
        r = await self.c.post("/pc/api/screens/revoke", headers=self.admin, json={"id": "nope"})
        self.assertEqual(r.status, 404)
        await ws.close()


if __name__ == "__main__":
    unittest.main()
