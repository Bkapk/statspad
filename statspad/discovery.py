# SPDX-License-Identifier: AGPL-3.0-or-later
"""mDNS (Bonjour) announcement: this PC answers to its own name, <mdns_name>.local, and is listed as the service
_statspad._tcp, so screens can find it again when its IP address changes.

python-zeroconf is pure Python, needs no admin rights and no Bonjour install, and works on Windows and macOS
(Phase 0: found in 1-13 ms from Windows and Android). Windows announces its own computer name only to itself, which
is why Statspad announces a name of its own.

The announcement follows address changes (checked every 30 s) and is withdrawn when the server stops.
"""
import asyncio
import socket

from . import access

SERVICE = "_statspad._tcp.local."
RECHECK = 30


def service_info(app, ips, port):
    from zeroconf.asyncio import AsyncServiceInfo
    p = app["pairing"]
    return AsyncServiceInfo(
        SERVICE, "%s.%s" % (("Statspad on " + p.device["name"])[:60], SERVICE),
        addresses=[socket.inet_aton(i) for i in ips], port=port,
        properties={"id": p.device["id"], "path": "/"},          # no version: it only helps an attacker
        server=app["mdns_host"] + ".")


async def announce(app):
    """aiohttp cleanup context: start the watcher (it registers as soon as there is a LAN address, also when the PC
    starts before its network is up), follow IP changes, unregister on stop."""
    zc = task = None
    state = {"info": None, "ips": []}
    try:
        from zeroconf import IPVersion
        from zeroconf.asyncio import AsyncZeroconf
        zc = AsyncZeroconf(ip_version=IPVersion.V4Only)
        app["rt"]["mdns"] = {"ok": False, "error": "no LAN address"}
        await _check(app, zc, state)
        task = asyncio.ensure_future(_follow(app, zc, state))
    except Exception as e:  # no multicast, port 5353 blocked: the screen still has the other rungs of the ladder
        app["rt"]["mdns"] = {"ok": False, "error": str(e)[:120]}
        print("mDNS: off (%s)" % str(e)[:120])
    yield
    if task:
        task.cancel()
    if zc:
        try:
            if state["info"]:
                await zc.async_unregister_service(state["info"])
                print("mDNS: withdrawn")
        finally:
            await zc.async_close()


async def _check(app, zc, state):
    """Register when the first LAN address appears; update the record when the addresses change."""
    now = access.lan_ipv4()
    if not now or now == state["ips"]:
        return
    new = service_info(app, now, app["rt"]["port"])
    if state["info"] is None:
        await zc.async_register_service(new, allow_name_change=True)
        print("mDNS: announcing %s (%s)" % (app["mdns_host"], ", ".join(now)))
    else:
        new.name = state["info"].name
        await zc.async_update_service(new)
        print("mDNS: address changed to %s" % ", ".join(now))
    state["info"], state["ips"] = new, now
    app["rt"]["mdns"] = {"ok": True, "host": app["mdns_host"], "ips": now}


async def _follow(app, zc, state):
    while True:
        await asyncio.sleep(RECHECK)
        try:
            await _check(app, zc, state)
        except Exception as e:
            print("mDNS: update failed: %s" % str(e)[:120])
