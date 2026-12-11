# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end check against a RUNNING server, run on the same PC: page, /hello, pairing refusals, challenge
sign-in, stats cadence, permissions. It pairs a temporary screen through the PC-only API (loopback + this user's admin key),
runs the checks, and revokes that screen again.
Usage: python tools/live_check.py http://127.0.0.1:8790 [ACTION_ID_TO_FIRE]
Only fires an action if you name one (the temporary screen then also gets the macros permission)."""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from statspad import paths  # noqa: E402
from statspad.pairing import Secrets, hmac_hex  # noqa: E402


def admin_key():
    try:
        cfg = json.loads(paths.config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    return Secrets(paths.data_dir(), use_keyring=cfg.get("keyring", True) is not False).get("admin")


async def main(base, fire):
    ok = True

    def check(name, cond, info=""):
        nonlocal ok
        ok &= bool(cond)
        print("%s  %s %s" % ("PASS" if cond else "FAIL", name, info))

    adm = {"X-Statspad-Admin": admin_key()}
    wsurl = base.replace("http", "ws", 1) + "/ws"
    async with aiohttp.ClientSession() as s:
        r = await s.get(base + "/")
        body = await r.text()
        check("page loads", r.status == 200 and "apple-mobile-web-app-capable" in body, "(%d, %d bytes)" % (r.status, len(body)))
        check("icon served", (await s.get(base + "/icon.png")).content_type == "image/png")
        h = await (await s.get(base + "/hello")).json()
        check("/hello: device id, no secrets", h.get("app") == "statspad" and h.get("id") and "key" not in h,
              "(%s, %s)" % (h.get("name"), h.get("host")))
        check("old /auth route gone", (await s.get(base + "/auth?token=x")).status == 404)
        check("wrong pairing code refused", (await s.post(base + "/pair", json={"code": "000000", "name": "x"})).status
              in (403, 429))
        check("admin API needs the admin key", (await s.get(base + "/pc/api/screens")).status == 403)
        check("cross-site WebSocket refused",
              (await s.get(base + "/ws", headers={"Origin": "http://evil.example"})).status == 403)

        check("/hello tells other sites nothing", set(await (await s.get(
            base + "/hello", headers={"Origin": "http://evil.example"})).json()) == {"app", "v"})

        async def sign_in(sid, key):
            ws = await s.ws_connect(wsurl)
            ch = await ws.receive_json(timeout=5)
            await ws.send_json({"type": "auth", "sid": sid, "mac": hmac_hex(key, "auth|" + ch.get("n", ""))})
            return ws, await ws.receive_json(timeout=5)

        ws, m = await sign_in("s0000000000000000", "not-a-real-key-123")
        check("unpaired screen refused", m.get("type") == "auth" and not m.get("ok"), "(%s)" % m.get("error"))
        await ws.close()

        perms = ["view", "macros"] if fire else ["view"]
        start = await (await s.post(base + "/pc/api/pair/start", headers=adm)).json()
        sub = await (await s.post(base + "/pair", json={"code": start["code"], "name": "live_check"})).json()
        rid = sub["request"]
        pend = (await (await s.get(base + "/pc/api/pair/pending", headers=adm)).json())["pending"]
        q = next(p for p in pend if p["name"] == "live_check")
        check("check number matches on both sides", q["check"] == sub["check"])
        await s.post(base + "/pc/api/pair/decide", headers=adm, json={"id": q["id"], "approve": True, "perms": perms})
        got = await (await s.post(base + "/pair/wait", json={"request": rid})).json()
        key, sid = got.get("key"), (got.get("screen") or {}).get("id")
        check("pairing: code -> approve -> key", bool(key), "(screen %s, %s)" % (sid, ", ".join(perms)))
        try:
            ws, a = await sign_in(sid, key)
            check("ws: signed in (challenge-response)", a.get("ok"))
            replay, r2 = await sign_in(sid, "x" * 22)
            check("a wrong answer is refused", not r2.get("ok"))
            await replay.close()
            hello = await ws.receive_json(timeout=5)
            check("ws: hello with buttons", hello["type"] == "hello" and hello["buttons"], "(%d buttons)" % len(hello["buttons"]))
            times, last = [], None
            while len(times) < 5:
                m = await ws.receive_json(timeout=5)
                if m["type"] == "stats":
                    times.append(time.time())
                    last = m
            gaps = [round(b - a, 2) for a, b in zip(times[1:], times[2:])]
            check("ws: stats ~1/s", all(0.7 < g < 1.3 for g in gaps), "gaps=%s" % gaps)
            check("stats: cpu/ram/net/disks present", last["cpu"] is not None and last["ram"] and last["net"] and last["disks"],
                  "cpu=%s%% ram=%.1fGB disks=%s gpu=%s" % (last["cpu"], last["ram"]["used"] / 2**30,
                                                        [d["name"] for d in last["disks"]], last["gpu"] and last["gpu"]["name"]))

            async def send(msg):
                await ws.send_str(json.dumps(msg))
                while True:
                    m = await ws.receive_json(timeout=5)
                    if m["type"] == "result":
                        return m

            r = await send({"type": "remote", "op": "on"})
            check("remote refused without the permission", not r["ok"] and r.get("need") == "remote")
            if fire:
                r = await send({"action": "shutdown /s"})
                check("unknown action rejected", not r["ok"] and r["error"] == "unknown action")
                r = await send({"action": fire})
                check("allow-listed action %r fired" % fire, r["ok"])
            else:
                r = await send({"action": hello["buttons"][0]["id"]})
                check("button refused without macros", not r["ok"] and r.get("need") == "macros")
            await ws.close()
        finally:
            if sid:
                r = await s.post(base + "/pc/api/screens/revoke", headers=adm, json={"id": sid})
                check("temporary screen revoked", r.status == 200)
    print("ALL PASS" if ok else "SOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    sys.exit(asyncio.run(main(sys.argv[1].rstrip("/"), sys.argv[2] if len(sys.argv) > 2 else None)))
