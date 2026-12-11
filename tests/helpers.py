# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared test helpers: pair a screen straight in the store and sign a WebSocket in with its key."""
import os
import sys
import unittest

from statspad import pairing

# Macro buttons and Lock PC, the window list, the clipboard and device batteries are Windows only (README, "Where it
# runs"); on a Mac, setup refuses them and the server reports "module off". Tests of those features run on Windows.
WINDOWS_FEATURES = unittest.skipUnless(sys.platform == "win32", "Windows-only feature (macros, Lock, windows, "
                                       "clipboard or device batteries)")
# The background launcher (start, stop, autostart), Windows paths and Win32 APIs.
WINDOWS_ONLY = unittest.skipUnless(os.name == "nt", "Windows launcher, paths or API")

ALL = list(pairing.PERMS)


class Key(str):
    """A screen key that remembers its screen id (sign-in needs both)."""
    sid = None


def pair(app, perms=ALL, name="Test screen", ip="127.0.0.1"):
    """Pair through the real code -> request -> approve -> collect flow. Returns (key, screen id)."""
    p = app["pairing"]
    code = p.new_code()["code"]
    status, body = p.submit(code, name, ip)
    assert status == 200, body
    rid = body["request"]
    short = p.requests[rid]["id"]
    p.decide(short, True, perms)
    r = p.collect(rid)
    key = Key(r["key"])
    key.sid = r["screen"]["id"]
    return key, key.sid


async def answer(ws, key, sid):
    """Reads the server's challenge and answers it the way the page does."""
    ch = await ws.receive_json(timeout=5)
    assert ch.get("type") == "challenge", ch
    await ws.send_json({"type": "auth", "sid": sid, "mac": pairing.hmac_hex(key, "auth|" + ch["n"])})
    return await ws.receive_json(timeout=5)


async def signed_in(client, perms=ALL, key=None):
    """A WebSocket signed in as a paired screen; the auth reply is consumed, so `hello` comes next."""
    if key is None:
        key, _ = pair(client.server.app, perms)
    ws = await client.ws_connect("/ws")
    m = await answer(ws, key, key.sid)
    assert m.get("type") == "auth" and m.get("ok"), m
    ws.ticket = m["ticket"]
    return ws
