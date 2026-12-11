# SPDX-License-Identifier: AGPL-3.0-or-later
"""Health: one row per part of Statspad, each "ok", "warn" or "fail" with a one-line fix.

The app page's Health tab (GET /app/api/health) and `statspad status` (GET /pc/api/health, the admin key) read the
same rows. Each check is quick: it reads what the server already knows (its port, mDNS, the last feed results), and
the few that ask something else (the firewall rule, Ollama) run on a worker thread with a time limit. A check that
doesn't answer in time is a "warn", never a hang.

    {"status": "ok" | "warn" | "fail", "checks": [{"id", "name", "status", "detail", "fix"}, ...]}
"""
import asyncio
import time

from . import modules, platform, ports

TIMEOUT = 3.0                    # s for one check
ORDER = {"ok": 0, "warn": 1, "fail": 2}
FIREWALL_HELP = "docs/install.md, Firewall"


def row(status, detail, fix=""):
    return {"status": status, "detail": detail, "fix": fix}


def _off(app, mid, what):
    """A module that is off is an "Off" row (off: true, status ok): nothing to fix, only where to turn it on."""
    if not modules.is_on(app, mid):
        reason = modules.support(app, modules.BY_ID[mid])
        return dict(row("ok", "Off" + (" (%s)" % reason if reason else ""), "" if reason else
                        "Turn %s on in Settings if you want it." % what), off=True)
    return None


def server(app):
    port = app["rt"].get("port")
    if not port:
        return row("warn", "Starting", "Wait a few seconds.")
    if not ports.FIRST <= port <= ports.LAST and not app["rt"].get("port_forced"):
        return row("warn", "Running on port %d, outside %d-%d: screens can't find it by themselves" %
                   (port, ports.FIRST, ports.LAST),
                   "Settings, Port: Reset, then restart Statspad. Or type this PC's address on the screen.")
    return row("ok", "Running on port %d" % port)


def discovery(app):
    m = app["rt"].get("mdns")                    # set only while announcing (discovery.announce), or by the demo
    if app["cfg"].get("mdns", True) is False and not m:
        return row("warn", "Off in config.json (\"mdns\": false)",
                   "Screens can still connect by this PC's IP address. Remove \"mdns\": false to turn it on.")
    if not m:
        return row("warn", "Not announcing yet", "Wait a few seconds; if it stays, restart Statspad.")
    if not m.get("ok"):
        return row("fail", "Can't announce on the network: %s" % m.get("error", "unknown"),
                   "Check that this PC is on Wi-Fi or Ethernet. Screens can still use the IP address.")
    return row("ok", "Announcing %s" % m.get("host", ""))


def firewall(app):
    check = getattr(platform.features(), "firewall_rule", None)
    if check is None:
        return row("ok", "Not checked on this system")
    r = check()
    if r.is_ok:
        return row("ok", "Inbound rule found (%s)" % r.detail if r.detail else "Inbound rule found")
    if r.is_absent:
        return row("warn", "No inbound rule named Statspad",
                   "If a screen can't connect, allow Statspad for Private networks (%s)." % FIREWALL_HELP)
    return row("warn", "Couldn't read the firewall rules: %s" % r.reason,
               "If a screen can't connect, check the rule by hand (%s)." % FIREWALL_HELP)


def updater(app):
    from . import updates
    if not modules.is_on(app, "updates"):
        return dict(row("ok", "Off", "Turn Updates on in Settings to hear about new versions."), off=True)
    v = app["updates"].view()
    if v["busy"]:
        return row("ok", "Busy: %s" % v["busy"])
    if v["error"]:
        return row("warn", "The last check failed: %s" % v["error"], "Check the internet connection, then Check now.")
    if v["note"] and not v["available"]:
        return row("ok", v["note"])                 # no release yet, or no network just now: calm, tried again later
    if not updates.installed():
        return row("ok", "This copy runs from source", "Update it with git pull and uv sync.")
    if v["available"]:
        return row("warn", "Statspad %s is available" % v["available"], "Install it from Overview.")
    if not v["checked"]:
        return row("ok", "Not checked yet", "Check now on Overview.")
    return row("ok", "Up to date (checked %s)" % _ago(v["checked"]))


def _feed(app, name, mid, what, fix):
    off = _off(app, mid, what)
    if off:
        return off
    f = app["rt"].get("feeds", {}).get(name)
    if f and f.get("error"):
        return row("fail", "The last update failed: %s" % f["error"], fix)
    if f or name in app["state"]["msg"]:
        return row("ok", "Updated %s" % _ago(f["at"]) if f else "Working")
    return row("warn", "Waiting for the first update", "Wait a minute; if it stays, check the internet connection.")


def weather(app):
    if modules.is_on(app, "weather") and not app["settings"].get("location"):
        return row("warn", "No place set", "Pick a place in setup (Weather).")
    return _feed(app, "weather", "weather", "Weather", "Check the internet connection; it tries again in 2 minutes.")


def markets(app):
    return _feed(app, "markets", "markets", "Markets", "Check the symbols and the internet connection.")


def media(app):
    off = _off(app, "media", "Media")
    if off:
        return off
    m = app.get("media")
    if m is None or getattr(m, "available", True) is False:
        return row("warn", "No media source on this PC", "Play something in a media app, then look again.")
    return row("ok", "Working")


def assistant(app):
    off = _off(app, "assistant", "Statsy")
    if off:
        return off
    from . import onboard
    ob = app["onboard"]
    st = ob.state
    if st.provider == "none":
        return row("warn", "No AI provider picked", "Pick one in setup (Statsy).")
    if st.provider == "ollama":
        o = ob.ollama()
        if not o["found"]:
            return row("fail", "Ollama isn't running on this PC", "Start Ollama, or pick another provider in setup.")
        if st.model and st.model not in o["models"]:
            return row("fail", "Ollama has no model %s" % st.model, "Run `ollama pull %s`, or pick another." % st.model)
        return row("ok", "Ollama%s" % (" (%s)" % st.model if st.model else ""))
    if st.provider in onboard.KEYED:
        if not app["pairing"].secrets.peek(onboard.KEYED[st.provider]):
            return row("fail", "No API key saved for %s" % st.provider, "Paste the key in setup (Statsy).")
        return row("ok", "%s, key saved" % {"openai": "OpenAI", "anthropic": "Anthropic"}[st.provider])
    name = dict(onboard.CLIS).get(st.cli, st.cli or "CLI")
    if not onboard.cli_path(app, st.cli):
        return row("fail", "%s isn't installed on this PC" % name, "Install it, or pick another provider in setup.")
    return row("ok", name)


RESTART = "Restart Statspad (tray icon, Quit, then open it again)."


def _stopped(app, m):
    """The first background task of module m that ended with an error, as "name: error", else None."""
    for name in m.tasks:
        t = app.get("jobs", {}).get(name)
        if t is not None and t.done() and not t.cancelled() and t.exception() is not None:
            e = t.exception()
            return "%s: %s" % (name, str(e)[:120] or type(e).__name__)
    return None


def module(mid):
    """The row of a module with no check of its own: Off, its stopped task (fail), or on and working."""
    def check(app):
        m = modules.BY_ID[mid]
        off = _off(app, mid, m.name)
        if off:
            return off
        err = _stopped(app, m)
        if err:
            return row("fail", "Stopped with an error (%s)" % err, RESTART)
        return row("ok", "Working" if any(p in app["state"]["msg"] for p in m.pushes) else "On")
    return check


def calendar(app):
    off = _off(app, "calendar", "Calendar")
    if off:
        return off
    if not app.get("demo_tasks", {}).get("calendar") and not app["onboard"].calendar_url():
        return row("warn", "No calendar link saved", "Paste a calendar link in setup (Calendar).")
    return _feed(app, "calendar", "calendar", "Calendar", "Check the calendar link and the internet connection.")


# The PC's own parts first, then one row per module (modules.REGISTRY order). A module with no special check of its own
# gets module(): Off, stopped with an error, or working. A new module gets a row by itself (test_health checks it).
SYSTEM = [("server", "Server", server), ("discovery", "Discovery (mDNS)", discovery),
          ("firewall", "Firewall rule", firewall)]
OWN = {"updates": ("Updates", updater), "weather": ("Weather", weather), "media": ("Media", media),
       "assistant": ("Statsy's AI provider", assistant), "markets": ("Markets", markets),
       "calendar": ("Calendar", calendar)}
CHECKS = SYSTEM + [(m.id,) + OWN.get(m.id, (m.name, module(m.id))) for m in modules.REGISTRY]


def _ago(t):
    s = max(0, int(time.time() - t))
    return "just now" if s < 60 else "%d min ago" % (s // 60) if s < 3600 else "%d h ago" % (s // 3600) \
        if s < 86400 else "%d days ago" % (s // 86400)


async def one(app, cid, name, fn, timeout=TIMEOUT):
    loop = asyncio.get_running_loop()
    try:
        r = await asyncio.wait_for(loop.run_in_executor(None, fn, app), timeout)
    except asyncio.TimeoutError:
        r = dict(row("warn", "Couldn't check: no answer within %g s" % timeout, "Look again in a moment."),
                 unchecked=True)
    except Exception as e:                          # a check that breaks is a warn with its reason, never a 500
        r = dict(row("warn", "Couldn't check: %s" % (str(e)[:120] or type(e).__name__), "Look again in a moment."),
                 unchecked=True)
    return dict(r, id=cid, name=name)


async def run(app, timeout=TIMEOUT, checks=None):
    """Every check at once (each within timeout s); the worst status is the overall one. at: when (epoch s)."""
    rows = await asyncio.gather(*[one(app, c, n, f, timeout) for c, n, f in (checks or CHECKS)])
    worst = max((r["status"] for r in rows), key=ORDER.get, default="ok")
    return {"status": worst, "checks": list(rows), "at": int(time.time())}
