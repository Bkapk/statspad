# SPDX-License-Identifier: AGPL-3.0-or-later
"""Statspad from the command line.

    statspad                    run the server in this window (same as `statspad run`; Ctrl+C stops it)
    statspad run                run the server in this window
    statspad start              start it in the background (installed app: through its tray app)
    statspad stop               stop the background server (installed app: the tray app stays)
    statspad status             running or not, the address to open, autostart, log file
    statspad autostart on|off   start at sign-in or not (installed app: the tray app's "Start at sign-in"; from
                                source: Task Scheduler task "Statspad" or ~/Library/LaunchAgents/statspad.plist)
    statspad supervise          from source: the background process itself (what `start` and the task launch)
    statspad version            print the version
    statspad open               start it if it isn't running, then open Statspad's app page (setup until it's done)
    statspad page app|setup|pair   open that page in this PC's browser (the tray menu uses it)
    statspad path add|remove    Windows, installed app: put the `statspad` command on your PATH (the installer)
    statspad purge --yes        delete everything: autostart, keychain entries and the data folder (uninstaller)
    statspad update             how to update (the tray app's "Check for updates"; from source: git and uv)
    statspad port [reset]       the port it runs on and the saved one; reset forgets the saved port, so the next
                                start tries 8790 first (the way back after it moved outside 8790-8799)

    statspad setup              open the setup page on this PC (a one-time link; after setup the page needs it)
    statspad pair [PERMS]       show a pairing code (and QR code) and approve the screen that enters it
    statspad screens            list paired screens, their permissions and when they were last seen
    statspad revoke ID          remove a screen; it is disconnected at once
    statspad rename ID NAME     rename a screen
    statspad allow ID PERMS     set a screen's permissions: view (always) plus any of media, remote,
                                macros, assistant, admin
    statspad mcp                the MCP server for an AI app on this PC, on stdin/stdout (docs/mcp.md)
    statspad mcp pair [macros]  give that AI app its own key (view; macros to let it press them)
    statspad demo [--setup|--app]  a demo with made-up data on http://127.0.0.1:8780/ (no network, nothing real,
                                no pairing on this PC); --setup starts at the first-run setup instead, --app at the
                                PC's app page (/app)

Options for any command: --data DIR, --config FILE, --port N (same as STATSPAD_DATA, _CONFIG, _PORT).
On the first run, `statspad` opens the setup page in this PC's browser and prints a one-time setup code for the
tablet; --no-browser (or STATSPAD_NO_BROWSER=1) keeps the browser closed.
`autostart on` writes the data folder, and the config file and port when overridden, into the task.

In the installed app the tray app (statspad-app, desktop/) runs the server and restarts it if it exits; start,
stop, open and autostart hand over to it (statspad/shell.py). From source, `supervise` is a small supervisor: it holds a named mutex (one copy per user), runs the server with no console
window, writes its output to logs/statspad.log in the data folder (rotating, 1 MB x 4), and starts the server again
if it exits (2 s, doubling up to 60 s). Settings and files live in the data folder (see statspad/paths.py);
STATSPAD_PORT, STATSPAD_DATA and STATSPAD_CONFIG override it.
"""
import hmac
import json
import logging
import logging.handlers
import os
import secrets
import socket
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import __version__, paths, ports, shell
from .platform import Unsupported
from .platform import current as os_adapter

TASK = "Statspad"                # its own name, so another app's scheduled task is never touched


def task_op(fn):
    """fn(TASK) on the from-source Task Scheduler task, or absent in a local test build: that task belongs to the
    real Statspad, so a test build never reads, runs or ends it (shell.is_test_build)."""
    if shell.is_test_build():
        from .platform import absent
        return absent()
    return fn(TASK)
MUTEX = "Local\\Statspad"
LOG_NAME = "statspad.log"
READY_WAIT = 30                  # seconds `start` waits for the server to answer
STOP_WAIT = 10                   # seconds `stop` waits for the processes to exit and the port to free


def _config():
    try:
        return json.loads(paths.config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def saved_port():
    """config.json "port": the preference the server tries first on its next start (None when unset). Checked by
    ports.check like every port the CLI reads: 8765 or a bad value raises ports.BadPort before any URL is made."""
    v = _config().get("port")
    return None if v is None else ports.check(v, "config.json \"port\"")


def running():
    """The server that runs from this data folder now, from its runtime.json: {"port", "pid", "id", "version"}, or
    None when there is none or its process has ended. Its port passed ports.check."""
    r = ports.runtime_read(paths.data_dir())
    if r is None:
        return None
    import psutil
    try:
        return r if psutil.pid_exists(r["pid"]) else None
    except (OSError, ValueError):
        return None


def port():
    """The port every CLI command talks to: STATSPAD_PORT/--port when set (strict), else the running server's real
    port (runtime.json), else the saved preference, else 8790. Every source goes through ports.check, so a reserved
    (8765), zero or out-of-range value raises ports.BadPort before a socket or URL is made."""
    over = paths.env("PORT")
    if over:
        return ports.check(over, "STATSPAD_PORT / --port")
    r = running()
    if r:
        return r["port"]
    return saved_port() or paths.DEFAULT_PORT


class ApiError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status                               # the HTTP status, if the server answered one


class Redirected(OSError):
    """The server answered a CLI request with a redirect. The CLI never follows one: a request with the admin key
    goes to the exact origin whose /hello was checked, or nowhere."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            fp.close()
        except Exception:
            pass
        raise Redirected("HTTP %d redirect to %s refused" % (code, newurl))


def _open(req, timeout):
    """Every CLI request to the server goes through here: no redirects followed (Redirected) and no proxy from the
    environment or the system settings, so what /hello checked is what receives the next request."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect()).open(req, timeout=timeout)


def _host():
    """The address the CLI reaches the server at: loopback for a wildcard binding (the default), else config.json
    "host" itself. None when that isn't a plain IP address or host name (no "/", "@", "?", port or spaces)."""
    import ipaddress
    import re
    host = _config().get("host") or "0.0.0.0"
    if not isinstance(host, str):
        return None
    if host in ("0.0.0.0", "::", ""):
        return "127.0.0.1"
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    return host if re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", host) else None


def origin(p):
    """The one origin ("http://host:port") the CLI uses for the server on port p, both for the token-free /hello
    check and for the request that carries the admin key. None for a malformed host.
    The port is checked first (never 8765)."""
    p = ports.check(p)
    host = _host()
    if host is None:
        return None
    return "http://%s:%d" % ("[%s]" % host if ":" in host else host, p)


def api(method, path, body=None):
    """The running server's PC-only API (the admin key from the keychain or data folder). The key is only sent to
    the Statspad that runs from this data folder: one origin is worked out once, its
    /hello must name this folder's device id, and the request with the key goes to that same origin with no
    redirect followed and no proxy."""
    from .pairing import KeychainUnavailable, Secrets, hmac_hex, proof_key
    p = port()                                            # ports.BadPort before the keychain or a socket
    base = origin(p)
    if base is None:
        raise ApiError("config.json \"host\" isn't an IP address or a host name, so no request was made.")
    mine = device_id()
    if mine is None:
        raise ApiError("Statspad isn't running: it hasn't started from %s yet. Start it with `statspad start` (or `statspad run`)."
                       % paths.data_dir())
    nonce = secrets.token_hex(16)
    got = hello_at(base, query="?a=" + nonce)
    if got is None:                                        # nothing there, another program, or another Statspad
        raise ApiError("This PC's Statspad isn't running on port %d, so its admin key wasn't sent. Start it with "
                       "`statspad start` (or `statspad run`); `statspad status` shows where it runs." % p)
    try:
        key = Secrets(paths.data_dir(), use_keyring=_config().get("keyring", True) is not False).get("admin")
    except KeychainUnavailable as e:
        raise ApiError(str(e))
    # /hello names the device id to anyone, so a program squatting the port could pass for it: only the server that
    # holds the admin key can sign this nonce for this host and port.
    u = urlsplit(base)
    want = hmac_hex(proof_key(key),"admin|%s|%s|%s" % (nonce, (u.hostname or "").lower(), u.port or 80))
    proof = got.get("admin_proof")
    if not (isinstance(proof, str) and hmac.compare_digest(proof, want)):
        raise ApiError("The program on port %d didn't prove it holds this PC's admin key, so the key wasn't sent. "
                       "Update and restart Statspad (`statspad stop`, `statspad start`); if that doesn't help, "
                       "another program is using the port." % p)
    req = urllib.request.Request(base + path, method=method,
                                 data=None if body is None else json.dumps(body).encode("utf-8"),
                                 headers={"X-Statspad-Admin": key, "Content-Type": "application/json"})
    try:
        with _open(req, 5) as r:
            return json.loads(r.read().decode("utf-8"))
    except Redirected as e:
        raise ApiError("Statspad on port %d answered with a redirect (%s); the request wasn't repeated anywhere else."
                       % (p, e))
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:                            # a 3xx urllib has no redirect handler for: not followed
            raise ApiError("Statspad on port %d answered with a redirect (HTTP %d); the request wasn't repeated "
                           "anywhere else." % (p, e.code))
        try:
            got = json.loads(e.read().decode("utf-8"))
            msg = got.get("message") or got.get("error")
        except (ValueError, AttributeError):
            msg = None
        raise ApiError(msg or "HTTP %d" % e.code, e.code)
    except (urllib.error.URLError, OSError):
        raise ApiError("Statspad isn't running on port %d. Start it with `statspad start` (or `statspad run`)."
                       % p)


def device_id():
    """This data folder's device id (pairing.json), or None before the server's first start."""
    try:
        v = json.loads((paths.data_dir() / "pairing.json").read_text(encoding="utf-8"))["device"]["id"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return v if isinstance(v, str) and v else None


def hello(p, timeout=1.5):
    """The /hello body when Statspad itself answers on the port: it says "statspad" and, once this data folder has
    a device id, the same id (so it is this install, not some other program or another Statspad). Else None. Not
    GET /: on the first run that redirects to the setup page. The port is checked first (never 8765)."""
    base = origin(p)
    return None if base is None else hello_at(base, timeout)


def hello_at(base, timeout=1.5, query=""):
    """hello() at one exact origin (see origin()); a redirect counts as no answer."""
    try:
        with _open(base + "/hello" + query, timeout) as r:
            body = json.loads(r.read(65536).decode("utf-8"))
    except (OSError, ValueError):
        return None
    if r.status != 200 or not isinstance(body, dict) or body.get("app") != "statspad":
        return None
    mine = device_id()
    if mine is None:
        return body                                        # no id yet (the server writes it on its first start)
    return body if body.get("id") == mine else None


def answers(p, timeout=1.5):
    """True when Statspad itself answers on the port (hello)."""
    return hello(p, timeout) is not None


def running_lines(p, body):
    """status: where the server runs now, apart from the saved preference, and which server it is.
    "yes, on port 8795 (saved port 8790)", or just "yes, on port 8790" when they agree; the second line names the
    server from its /hello."""
    try:
        saved = saved_port()
        pref = "saved port %d" % saved if saved else "no saved port; the default is %d" % paths.DEFAULT_PORT
    except ports.BadPort as e:
        saved, pref = None, "%s; it moves off it at the next start" % e
    if body is None:
        return ["Running:    no (%s)" % pref]
    who = "Statspad %s" % (body.get("v") or "?")
    if body.get("name"):
        who += ", \"%s\"" % body["name"]
    if body.get("id"):
        who += ", device id %s" % body["id"]
    r = running()
    if r and r["port"] == p:
        who += ", PID %d" % r["pid"]
    where = "yes, on port %d" % p if saved == p else "yes, on port %d (%s)" % (p, pref)
    return ["Running:    %s" % where, "Server:     %s" % who]


def pidfile():
    return paths.logs_dir() / "statspad.pid"


def read_pids():
    try:
        state = json.loads(pidfile().read_text())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def clear_pids():
    try:
        pidfile().unlink()
    except OSError:
        pass


def stamp(osa, pid):
    """What the PID file keeps per process: the PID and its creation time."""
    i = osa.identity(pid)
    return {"pid": pid, "created": i["created"] if i else None}


ROLES = {"supervisor": "supervise", "server": "run"}     # PID-file role -> the statspad command it runs
VALUE_OPTS = {"--data", "--config", "--port"}


def split_cmdline(s):
    """A Windows command line split the way programs see it (CommandLineToArgvW rules: whitespace separates,
    double quotes group, backslashes are literal unless they precede a quote)."""
    args, cur, have, quoted, i = [], [], False, False, 0
    while i < len(s):
        c = s[i]
        if c == "\\":
            n = 0
            while i < len(s) and s[i] == "\\":
                n += 1
                i += 1
            if i < len(s) and s[i] == '"':
                cur.append("\\" * (n // 2))
                if n % 2:
                    cur.append('"')
                    i += 1
            else:
                cur.append("\\" * n)
            have = True
        elif c == '"':
            if quoted and i + 1 < len(s) and s[i + 1] == '"':      # "" inside quotes: a literal quote
                cur.append('"')
                i += 2
                continue
            quoted, have = not quoted, True
            i += 1
        elif c in " \t" and not quoted:
            if have:
                args.append("".join(cur))
                cur, have = [], False
            i += 1
        else:
            cur.append(c)
            have = True
            i += 1
    if have:
        args.append("".join(cur))
    return args


def runs_statspad(argv, command):
    """True when argv is Python running statspad's `command`: `python [-flags] -m statspad [opts] command ...`, or the
    statspad console script (`python ...\\Scripts\\statspad(.exe|-script.py) [opts] command`), or the installed
    app's own program (`statspad.exe [opts] command`)."""
    if not argv:
        return False
    if os.path.basename(argv[0]).lower() in paths.FROZEN_NAMES:
        return _command_is(argv, 1, command)
    if not os.path.basename(argv[0]).lower().startswith("python"):
        return False
    i = 1
    while i < len(argv) and argv[i].startswith("-") and argv[i] != "-m":
        i += 1                                             # interpreter flags such as -X utf8 -u
        if argv[i - 1] in ("-X", "-W") and i < len(argv):
            i += 1
    if i + 1 < len(argv) and argv[i] == "-m" and argv[i + 1] == "statspad":
        i += 2
    elif i < len(argv) and os.path.basename(argv[i]).lower() in ("statspad", "statspad.exe", "statspad-script.py"):
        i += 1
    else:
        return False
    return _command_is(argv, i, command)


def _command_is(argv, i, command):
    while i < len(argv):                                   # our own options may come before the command
        a = argv[i]
        if a in VALUE_OPTS:
            i += 2
        elif a == "--no-browser" or a.split("=", 1)[0] in VALUE_OPTS:
            i += 1
        else:
            return a == command
    return False


def ours(osa, entry, role):
    """True only while a stored entry is still the same Statspad process in that role: same creation time, and a
    Python whose parsed command line runs `statspad <command>` (supervise or run). A PID that Windows reused for
    another program never matches, nor does an entry from an older PID file without a creation time, nor some
    other Python that merely has "statspad" in a path."""
    if not isinstance(entry, dict) or not entry.get("pid") or entry.get("created") is None:
        return False
    i = osa.identity(entry["pid"])
    if not i or i["created"] != entry["created"]:
        return False
    return our_program(i["exe"]) and runs_statspad(split_cmdline(i["cmdline"] or ""), ROLES[role])


def our_program(exe):
    """A Python, or one of the installed app's programs in this install's own folder (never a statspad.exe
    somewhere else)."""
    name = os.path.basename(exe or "").lower()
    if name.startswith("python"):
        return True
    if name not in paths.FROZEN_NAMES or not paths.frozen():
        return False
    return os.path.normcase(os.path.dirname(os.path.abspath(exe))) == \
        os.path.normcase(os.path.dirname(os.path.abspath(sys.executable)))


def same_process(osa, entry):
    """True while the process in a stored entry still runs: same PID and same creation time."""
    i = osa.identity(entry["pid"])
    return bool(i) and i["created"] == entry["created"]


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "<pc-ip>"
    finally:
        s.close()


# ---------- the server, in this window ----------
def run():
    from . import server
    server.main()
    return 0


# ---------- the background process ----------
def supervise():
    osa = os_adapter()
    if not osa.single_instance(MUTEX):                     # another copy runs
        return 0
    logs = paths.logs_dir()
    logs.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("statspad")
    h = logging.handlers.RotatingFileHandler(logs / LOG_NAME, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    job = osa.kill_on_close_job()
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", STATSPAD_BACKGROUND="1")
    delay = 2
    log.info("supervisor %d started", os.getpid())
    me = stamp(osa, os.getpid())
    while True:
        t0 = time.time()
        child = osa.spawn_hidden(osa.statspad_cmd() + ["run"], paths.data_dir(), env)
        osa.add_to_job(job, child)
        pidfile().write_text(json.dumps({"port": port(), "supervisor": me, "server": stamp(osa, child.pid),
                                         "since": time.time()}))
        log.info("server started (pid %d)", child.pid)
        for raw in child.stdout:
            log.info("%s", raw.decode("utf-8", "replace").rstrip())
        code = child.wait()
        log.info("server exited with code %s", code)
        delay = 2 if time.time() - t0 > 60 else min(60, delay * 2)
        time.sleep(delay)


# ---------- the installed app: the tray app runs the server ----------
def wait_for(up, seconds):
    """Wait until answers(port()) is `up`; True when it is."""
    deadline = time.monotonic() + seconds
    while True:
        if answers(port()) == up:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def health_lines():
    """`statspad status`: the app page's Health rows (GET /pc/api/health with the admin key; statspad/health.py).
    Only when the server answers; an error is one line, never a crash."""
    try:
        h = api("GET", "/pc/api/health")
    except (ApiError, ports.BadPort) as e:
        return ["Health:     couldn't check (%s)" % str(e).split("\n")[0][:160]]
    if not isinstance(h, dict) or not isinstance(h.get("checks"), list):
        return ["Health:     couldn't check (an answer Statspad doesn't give)"]
    mark = {"ok": "ok  ", "warn": "WARN", "fail": "FAIL"}
    out = ["Health:     %s" % {"ok": "all good", "warn": "warnings", "fail": "problems"}.get(h.get("status"), "?")]
    for c in h["checks"]:
        if not isinstance(c, dict):
            continue
        st = "off " if c.get("off") else mark.get(c.get("status"), "?   ")
        line = "  %s %-22s %s" % (st, str(c.get("name", ""))[:22], str(c.get("detail", ""))[:120])
        if c.get("fix") and c.get("status") != "ok":
            line += "  -> %s" % str(c["fix"])[:160]
        out.append(line)
    return out


def shell_status():
    p = port()                                             # ports.BadPort (8765, 0, ...) before any request
    body = hello(p)
    for line in running_lines(p, body):
        print(line)
    if body is not None:
        for line in health_lines():
            print(line)
    print("Runs from:  the Statspad tray app (%s)" % shell.app_path())
    print("Open:       http://%s:%d/  (pair a screen with `statspad pair`)" % (lan_ip(), p))
    a = shell.ShellAutostart().get()
    print("Autostart:  %s" % ("on" if a.is_ok else "off" if a.is_absent else "unknown (%s)" % a.reason))
    print("Data:       %s" % paths.data_dir())
    print("Log:        %s" % (paths.logs_dir() / LOG_NAME))
    return 0


def shell_start():
    if answers(port()):
        print("Already running.")
        return 0
    if shell.run_app(["--start"], wait=False):
        print("Couldn't start Statspad's tray app (%s)." % shell.app_path())
        return 1
    if not wait_for(True, READY_WAIT):
        print("Statspad did not answer on port %d within %d s. See the log: %s"
              % (port(), READY_WAIT, paths.logs_dir() / LOG_NAME))
        return 1
    print("Started.")
    shell_status()
    return 0


def shell_stop(quit_app=False):
    """Stop the server (quit_app: and the tray app). The tray app stops its own server; nothing else is killed."""
    was = answers(port())
    code = shell.run_app(["--quit" if quit_app else "--stop"])
    if code:
        print("Statspad's tray app couldn't be asked to stop (%s)." % code)
        return 1
    if not wait_for(False, STOP_WAIT + 5):
        print("Statspad still answers on port %d. Quit it from its tray icon, then try again." % port())
        return 1
    print("Stopped." if was else "It wasn't running.")
    if was and not quit_app:
        print("The tray app keeps running: Start server in its menu, or `statspad start`.")
    return 0


# ---------- commands ----------
def status(quiet=False):
    p = port()                                             # ports.BadPort before the port list is read
    osa, state = os_adapter(), read_pids()
    sup = state["supervisor"]["pid"] if ours(osa, state.get("supervisor"), "supervisor") else None
    lpid = osa.listener(p)
    if not quiet:
        body = hello(p) if lpid else None
        if body is not None:                               # the server itself answers: its real port and identity
            for line in running_lines(p, body):
                print(line)
            for line in health_lines():
                print(line)
        else:
            print("Running:    %s" % ("starting" if sup else
                                       "NO (port %d is used by another program, PID %s)" % (p, lpid) if lpid else
                                       "no"))
        if sup:
            print("PID:        %d (background), server %s" % (sup, lpid or "not listening yet"))
        print("Open:       http://%s:%d/  (pair a screen with `statspad pair`)" % (lan_ip(), p))
        a = task_op(osa.task_query)
        print("Autostart:  %s" % ("on (task: %s)" % TASK if a.is_ok else "off" if a.is_absent else
                                  "unknown (%s)" % a.reason))
        print("Data:       %s" % paths.data_dir())
        print("Log:        %s" % (paths.logs_dir() / LOG_NAME))
    return sup, lpid


def wait_ready(done_msg):
    """The one readiness check for `start`: our supervisor alive, a listener on the port, and that listener serves
    the Statspad page, before a monotonic deadline. 0 when ready, else 1 with the reason."""
    deadline = time.monotonic() + READY_WAIT
    sup = lpid = None
    while True:
        sup, lpid = status(quiet=True)
        if sup and lpid and answers(port()):
            print(done_msg)
            status()
            return 0
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    why = ("the background process isn't running" if not sup else
           "nothing is listening on port %d" % port() if not lpid else
           "port %d answers, but not with the Statspad page" % port())
    print("Statspad did not start within %d s: %s. See the log: %s"
          % (READY_WAIT, why, paths.logs_dir() / LOG_NAME))
    return 1


def start():
    if shell.installed():
        return shell_start()
    sup, lpid = status(quiet=True)                         # ports.BadPort first
    osa = os_adapter()
    if sup:                                                # found one: it must still pass the same check
        print("Already running in the background; checking that it answers...")
        return wait_ready("Running.")
    if lpid and answers(port()):
        print("Statspad already answers on port %d (PID %d, e.g. `statspad run` in a window). Stop that first."
              % (port(), lpid))
        return 1
    if lpid and paths.env("PORT"):                         # an override is strict: that port or nothing
        print("Port %d is used by PID %d, and it was set with STATSPAD_PORT or --port. Free it or pick another."
              % (port(), lpid))
        return 1
    if lpid:                                               # another program: the server moves and saves the port
        print("Port %d is used by another program (PID %d); Statspad will use a free port next to it." % (port(), lpid))
    paths.data_dir().mkdir(parents=True, exist_ok=True)
    task = task_op(osa.task_query)
    if task.is_failed:
        print("Could not start Statspad: %s" % task.reason)
        return 1
    try:
        if task.is_ok:
            r = osa.task_run(TASK)
            if r.is_failed:
                print("Could not start the autostart task \"%s\": %s" % (TASK, r.reason))
                return 1
        else:
            osa.spawn_detached(osa.statspad_cmd(True) + ["supervise"], paths.data_dir())
    except OSError as e:
        print("Could not start Statspad: %s" % e)
        return 1
    return wait_ready("Started.")


def stop():
    """0 only when everything was confirmed stopped: the autostart task ended or verified not running (or absent),
    every process we started gone and off the port. A refused or timed-out task end, or a port list that can't be
    read, is a failure (exit 1), never "it wasn't running"."""
    if shell.installed():
        return shell_stop()
    port()                                                 # ports.BadPort before anything is ended or read
    osa = os_adapter()
    try:
        return _stop(osa, read_pids())
    except OSError as e:
        print("Could not confirm that Statspad stopped: %s. The PID file was kept; try again." % e)
        return 1


def _stop(osa, state):
    task = task_op(osa.task_end)                           # ok: not running now; absent: no task; failed: unknown
    roles = ("supervisor", "server")                       # supervisor first, so it can't restart the server
    verified = {r: ours(osa, state.get(r), r) for r in roles}
    killed, notes = [], {}
    for r in roles:
        if verified[r] and ours(osa, state[r], r):            # checked again right before the kill
            ok, msg = osa.kill_tree(state[r]["pid"])
            killed.append(r)
            if not ok:
                notes[r] = msg or "taskkill failed"
    stale = [r for r in roles if state.get(r) and not verified[r]]
    # confirm: every process we killed has exited (same PID and creation time gone) and none of them still
    # holds the port, before a monotonic deadline
    deadline = time.monotonic() + STOP_WAIT
    while True:
        alive = [r for r in killed if same_process(osa, state[r])]
        holder = osa.listener(port())
        held = holder is not None and holder in [state[r]["pid"] for r in killed]
        if not alive and not held:
            break
        if time.monotonic() >= deadline:
            for r in alive:
                print("Could not stop the %s (PID %d)%s. It is still running." %
                      (r, state[r]["pid"], ": " + notes[r] if r in notes else ""))
            if held:
                print("Port %d is still held by PID %d." % (port(), holder))
            print("The PID file was kept. Try again, or end those processes in Task Manager.")
            return 1
        time.sleep(0.25)
    if state:
        clear_pids()                                       # every process it named is confirmed gone
    if task.is_failed:
        if killed:
            print("Stopped PID %s." % ", ".join(str(state[r]["pid"]) for r in killed))
        print("Could not end the autostart task \"%s\": %s. Statspad may still be running from it; try again, or "
              "end the task in Task Scheduler." % (TASK, task.reason))
        return 1
    if killed:
        print("Stopped (PID %s)." % ", ".join(str(state[r]["pid"]) for r in killed))
    elif stale:
        print("It wasn't running. The saved PIDs were stale (ended, or reused by another program); cleared them "
              "and stopped nothing.")
    else:
        print("It wasn't running.")
    left = osa.listener(port())
    if left:
        print("Port %d is still used by PID %d, which this launcher didn't start (`statspad run`?)." % (port(), left))
    return 0


def task_args():
    """The task's command line pins what this call uses: the data folder always, the config file and port when
    they were overridden. Task Scheduler starts with the user's normal environment, so a one-off
    STATSPAD_DATA/CONFIG/PORT would otherwise be lost."""
    args = paths.launcher()[1:] + ["supervise", "--data", str(paths.data_dir().resolve())]
    if paths.env("CONFIG"):
        args += ["--config", str(paths.config_path().resolve())]
    if paths.env("PORT"):
        args += ["--port", str(port())]
    return args


def launch_agent():
    """macOS: the LaunchAgent (statspad.platform.macos); None elsewhere."""
    if sys.platform != "darwin":
        return None
    from .platform import features
    return features("darwin").autostart()


class TaskAutostart:
    """Windows: the Task Scheduler task. get() and set(on) return an Op (statspad.platform): ok, absent or failed."""

    def get(self):
        return os_adapter().task_query(TASK)

    def set(self, on):
        osa = os_adapter()
        if on:
            try:
                paths.data_dir().mkdir(parents=True, exist_ok=True)
            except OSError as e:
                from .platform import failed
                return failed("couldn't create the data folder: %s" % e)
            return osa.task_create(TASK, osa.task_xml(port(), paths.data_dir(), task_args()))
        return osa.task_delete(TASK)                       # absent: Task Scheduler says there is no task


def autostart_obj():
    """The installed app: the tray app's "Start at sign-in". From source: the LaunchAgent on macOS, the Task
    Scheduler task on Windows."""
    return shell.autostart() or launch_agent() or TaskAutostart()


def autostart_on():
    sa = shell.autostart()
    la = None if sa else launch_agent()
    r = (sa or la or TaskAutostart()).set(True)
    if r.is_failed:
        print("Couldn't confirm that autostart is on: %s." % r.reason)
        return 1
    print("Autostart on: Statspad's tray app starts when you sign in." if sa else
          "Autostart on: Statspad starts when you sign in (%s)." % la.path if la else
          "Autostart on: Statspad starts hidden 15 s after you sign in.")
    return 0


def autostart_off():
    r = autostart_obj().set(False)
    if r.is_failed:
        print("Autostart may still be on: %s. Nothing was removed; try again." % r.reason)
        return 1
    if r.is_absent:
        print("Autostart was already off.")
    elif sys.platform == "darwin" or shell.installed():
        print("Autostart off.")
    else:
        print("Autostart off. A copy running now keeps running until `statspad stop` or sign-out.")
    return 0


def autostart(args):
    fn = {"on": autostart_on, "off": autostart_off}.get(args[0] if args else None)
    if not fn:
        print("Usage: statspad autostart on|off")
        return 2
    return fn()


# ---------- pairing (talks to the running server) ----------
def ask(prompt):
    if not sys.stdin or not sys.stdin.isatty():
        return ""                                          # nobody to answer: never approve on our own
    try:
        return input(prompt)
    except EOFError:
        return ""


def show_qr(url):
    try:
        import segno
        segno.make(url, error="m").terminal(compact=True)
    except Exception:
        pass                                               # a console without block characters: the code is enough


def parse_perms(words):
    perms = []
    for w in words:
        perms += [p for p in w.replace(",", " ").split() if p]
    return perms


def pair(args):
    """Shows the pairing offer (the one setup or the app shows, if one is live) and waits for a screen. It acts only
    on screens that used an offer it showed. With permissions it asks the server to hold link pairings for a
    decision (a one-tap pairing gets view and media only), and puts them on the offer: Approve grants them here, in
    setup or in the app, and a decision made there is reported here too."""
    perms = parse_perms(args) or None
    view = "cli-" + secrets.token_hex(6)
    body = {"view": view, "fresh": False, "approve": perms is not None}
    if perms is not None:
        body["perms"] = perms

    def show(start):
        click = start.get("approve") or start.get("ask_first") or start.get("first")
        print("\nScan this on the screen to pair it%s:" % (" (you approve it here, or on the PC)" if click else ""))
        if start.get("perms"):
            print("A screen that uses it asks for: %s" % ", ".join(start["perms"]))
        show_qr(start.get("link") or start["urls"][0])
        print("Or on the screen, open %s" % start["urls"][-1])
        if len(start["urls"]) > 1:
            print("  (or %s)" % start["urls"][0])
        print("and enter this code:\n\n        %s %s\n" %(start["code"][:3], start["code"][3:]))
        print("The link and the code work once, for %d s. Waiting for the screen... (Ctrl+C to stop)"
              % start["expires_in"])

    try:
        start = api("POST", "/pc/api/pair/start", body)
    except ApiError as e:
        print(e)
        return 1
    show(start)
    mine = {start["offer"]}                               # every offer this run showed
    deadline = time.time() + start["expires_in"] + 5
    try:
        while time.time() < deadline:
            got = api("GET", "/pc/api/pair/pending?view=%s&offer=%s" % (view, start["offer"]))
            joined = [j for j in got.get("joined", []) if j.get("offer") in mine]
            if joined:
                j = joined[0]
                print("\nPaired \"%s\" (%s) by link, as %s (view, media). It connects by itself now." %
                      (j["name"], j["ip"], j["id"]))
                print("Not yours? statspad revoke %s" % j["id"])
                api("POST", "/pc/api/pair/dismiss", {"id": j["id"]})
                return 0
            done = [d for d in got.get("decided", []) if d.get("offer") in mine]
            if done:                                      # decided in setup or the app
                s = done[0].get("screen")
                if s:
                    print("\nApproved on the PC: \"%s\" paired as %s (%s). It connects by itself now." %
                          (s["name"], s["id"], ", ".join(s["perms"])))
                    return 0
                print("\nDeclined on the PC.")
                return 1
            pending = [q for q in got["pending"] if q.get("offer") in mine]
            if pending:
                q = pending[0]
                print("\n\"%s\" (%s) wants to pair. Check number: %s" % (q["name"], q["ip"], q["check"]))
                print("Approve only if the screen in your hand shows the same check number.")
                shown = q.get("perms") or perms or ["view", "media"]
                yes = ask("Allow it (%s)? [y/N] " % ", ".join(shown)).strip().lower()
                try:                                      # exactly what the prompt showed
                    r = api("POST", "/pc/api/pair/decide", {"id": q["id"], "approve": yes in ("y", "yes"),
                                                            "perms": shown})
                except ApiError as e:
                    if e.status != 404:                   # full, not running...: say so
                        raise
                    continue                              # decided on the PC meanwhile: `decided` says how
                if r.get("screen"):
                    s = r["screen"]
                    print("Paired \"%s\" as %s (%s). It connects by itself now." % (s["name"], s["id"],
                                                                                   ", ".join(s["perms"])))
                    if len(s["perms"]) < 6:
                        print("To allow more: statspad allow %s view media remote macros assistant admin" % s["id"])
                    return 0
                print("Denied.")
                return 1
            if got.get("offer") != start["offer"]:        # "New link" elsewhere, or the offer was used or ran out
                if got.get("offer") is None and time.time() >= deadline - 5:
                    break
                start = api("POST", "/pc/api/pair/start", body)
                if start["offer"] not in mine:
                    print("\nThe pairing link changed (a new one was made, or it was used).")
                    show(start)
                    mine.add(start["offer"])
                    deadline = time.time() + start["expires_in"] + 5
                continue
            time.sleep(1)
    except ApiError as e:
        print(e)
        return 1
    except KeyboardInterrupt:
        return 1
    finally:
        try:
            api("POST", "/pc/api/pair/stop", {"view": view})
        except Exception:
            pass
    print("The code expired. Run `statspad pair` again.")
    return 1


def ago(t):
    if not t:
        return "never"
    s = int(time.time() - t)
    return "just now" if s < 60 else "%d min ago" % (s // 60) if s < 3600 else "%d h ago" % (s // 3600) \
        if s < 86400 else "%d days ago" % (s // 86400)


def screens():
    try:
        r = api("GET", "/pc/api/screens")
    except ApiError as e:
        print(e)
        return 1
    print("%s (%s, %s), secrets in the %s" % (r["device"]["name"], r["device"]["id"], r["host"], r["secrets"]))
    if r.get("legacy_token"):
        print("Legacy: an old shared token is set (config.json \"token\" or .token). It is not accepted; re-pair.")
    if not r["screens"]:
        print("No paired screens. Pair one with `statspad pair`.")
    for s in r["screens"]:
        print("  %-10s %-24s %-28s %s, last seen %s%s" % (
            s["id"], s["name"], " ".join(s["perms"]), s["last_ip"] or "-", ago(s["last_seen"]),
            "  (online)" if s["id"] in r["online"] else ""))
    return 0


def setup_link(clicked=False, note=None, page="setup"):
    """`statspad setup`: open the setup page on this PC through a one-time link (the setup API needs the admin key
    once setup is done; the link trades it for a 30-minute session in this browser). `clicked`: a person opened
    Statspad from the Start menu or the installer (no terminal), so the browser opens unless STATSPAD_NO_BROWSER or
    CI says no. page="app": the PC's app page (/app/open, statspad/app_window.py) instead of setup."""
    from . import onboard
    body = {"page": "app"} if page == "app" else {}
    if note:
        body["note"] = note
    try:
        r = api("POST", "/pc/api/setup/link", body) if body else api("POST", "/pc/api/setup/link")
    except ApiError as e:
        print(e)
        return 1
    if r.get("setup_code"):
        print("Setup code for the tablet: %s (10 minutes)" % r["setup_code"])
    if onboard.may_open_browser() or (clicked and onboard.may_open_browser(clicked=True)):
        import webbrowser
        webbrowser.open(r["url"])
        print("Opened %s in your browser." % ("Statspad" if page == "app" else "the setup page"))
    else:
        print("Open this on this PC within %d s (it works once): %s" % (r["expires_in"], r["url"]))
    return 0


def tell(text):
    """A message for the person who clicked: printed, and shown in a box when there is no console to print to
    (a command started without a console window)."""
    print(text)
    if sys.stdout is None:
        show = getattr(os_adapter(), "message", None)
        if show:
            show("Statspad", text)


def open_cmd():
    """`statspad open`: what the Start menu entry and the installer's last page run. Starts Statspad in the
    background when it isn't running, then opens Statspad's app page in this PC's browser (a one-time link; before
    setup is done the app page goes on to setup). When it already runs, no second copy starts. The installed app:
    the tray app does all that in its own window (a second launch hands over to the first)."""
    if shell.installed():
        return 1 if shell.run_app([], wait=False) else 0
    sup, lpid = status(quiet=True)
    running = bool(lpid) and answers(port())
    if running:
        print("Statspad is already running.")
    else:
        code = start()
        if code:
            tell("Statspad couldn't start. The reason is in the log: %s" % (paths.logs_dir() / LOG_NAME))
            return code
    code = setup_link(clicked=True, note="running" if running else None, page="app")
    if code:
        tell("Statspad is running, but its page couldn't be opened. Run `statspad page app` in a terminal.")
    return code


def purge(args):
    """`statspad purge --yes`: the uninstaller's "delete my data". Turns autostart off, stops Statspad, deletes this
    data folder's keychain entries ("Statspad"), then the data folder. Only a folder named Statspad (or statspad):
    a mistyped --data never deletes some other folder."""
    if args != ["--yes"]:
        print("Usage: statspad purge --yes   (deletes settings, pairings, keychain entries and the data folder)")
        return 2
    import shutil
    from .pairing import Secrets
    d = paths.data_dir().resolve()
    if d.name.lower() != "statspad":
        print("Refused: %s isn't a Statspad data folder (its name must be Statspad)." % d)
        return 1
    problems = []
    if autostart_obj().set(False).is_failed:
        problems.append("autostart may still be on (`statspad autostart off`)")
    try:
        if shell_stop(quit_app=True) if shell.installed() else stop():
            problems.append("Statspad may still be running (`statspad stop`)")
    except ports.BadPort as e:                             # a bad saved port never blocks deleting the data
        problems.append("couldn't check that Statspad stopped (%s)" % e)
    gone, bad = Secrets(d, use_keyring=_config().get("keyring", True) is not False).forget_all()
    problems += ["keychain entry %s" % b for b in bad]
    if d.exists():
        left = []
        keep_going = {"onexc" if sys.version_info >= (3, 12) else "onerror": lambda fn, p, exc: left.append(p)}
        shutil.rmtree(d, **keep_going)
        if d.exists():
            problems.append("%d file(s) in %s couldn't be deleted, e.g. %s" % (len(left), d, left[0] if left else d))
    print("Deleted %d keychain entr%s%s." % (len(gone), "y" if len(gone) == 1 else "ies",
                                            "" if d.exists() else " and the data folder %s" % d))
    if problems:
        print("Not everything was removed: %s." % "; ".join(problems))
        return 1
    return 0


def update_cmd(args):
    """`statspad update`: how to update. The installed app updates through its tray app (one updater, which
    verifies the signature before anything runs: statspad/updates.py); a copy run from source with git and uv."""
    if args:
        print("Usage: statspad update")
        return 2
    print("This is Statspad %s." % __version__)
    if shell.installed():
        print("Click Statspad's tray icon, then Check for updates (it installs a verified update with one more "
              "click). With \"Updates\" on in setup (`statspad setup`, on by default), the setup page, Settings and an "
              "admin screen can install it too.")
    else:
        print("This copy runs from source: update it with `git pull` and `uv sync` (docs/install.md).")
    return 0


PAGES = ("app", "setup", "pair", "dashboard")


def page_cmd(args):
    """`statspad page app|setup|pair [--running]`: open a page in this PC's browser (the tray menu runs it). app (the
    PC's app page, statspad/app_window.py), setup and pair through a one-time link (the page signs in by itself);
    --running: the page says Statspad was already running. The browser stays closed under STATSPAD_NO_BROWSER or CI
    (the link is printed instead). `dashboard` opens the app page too: the screens' dashboard asks for a pairing
    code, and this PC never needs one (screens open it at the address the app page shows)."""
    which = args[0] if args else None
    if which not in PAGES or any(a != "--running" for a in args[1:]):
        print("Usage: statspad page app|setup|pair [--running]")
        return 2
    if which == "dashboard":
        print("The dashboard is for your screens; this PC has its own page, which opens now.")
        which = "app"
    if which == "app":
        return setup_link(clicked=True, page="app")
    note = "pair" if which == "pair" else "running" if "--running" in args else None
    return setup_link(clicked=True, note=note)


# ---------- `statspad path add|remove`: the installed app's folder on the user's PATH (Windows) ----------
def _norm(p):
    return os.path.normcase(os.path.normpath(os.path.expandvars(p.strip().strip('"')))) if p.strip() else ""


def path_with(current, folder):
    """The PATH value with folder appended, unless it is already there (any case, trailing slash or quotes)."""
    parts = [p for p in (current or "").split(";") if p.strip()]
    if any(_norm(p) == _norm(folder) for p in parts):
        return current or ""
    return ";".join(parts + [folder])


def path_without(current, folder):
    """The PATH value without folder (every copy of it); the rest kept as it was."""
    parts = [p for p in (current or "").split(";") if p.strip()]
    return ";".join(p for p in parts if _norm(p) != _norm(folder))


def path_cmd(args):
    """The installer adds the folder of statspad.exe to the user's PATH (HKCU\\Environment, no admin), so a new
    terminal knows `statspad`; the uninstaller removes it again. Only the installed app, only on Windows."""
    if args not in (["add"], ["remove"]):
        print("Usage: statspad path add|remove")
        return 2
    if not paths.frozen() or os.name != "nt":
        print("Only the installed app on Windows changes the PATH (from source: `uv run statspad`).")
        return 1
    from .platform import windows
    folder = os.path.dirname(os.path.abspath(sys.executable))
    current, kind = windows.user_path()
    add = args == ["add"]
    new = path_with(current, folder) if add else path_without(current, folder)
    changed = new != (current or "")
    if changed:
        windows.set_user_path(new, kind)
    print("%s: %s your PATH%s; new terminals see it." % (folder, "on" if add else "off",
                                                          "" if changed else " (it already was)"))
    return 0


def admin_call(path, body, done):
    try:
        api("POST", path, body)
    except ApiError as e:
        print(e)
        return 1
    print(done)
    return 0


def mcp_connect():
    """A factory for statspad.mcp.Server: one Link to the Statspad on this PC, with the AI client's key from the
    keychain (or the data folder's private file, like the PC's own keys). Raises mcp.Refused when there is none."""
    from . import mcp
    from .pairing import KeychainUnavailable, Secrets
    cfg = _config()
    host = _host()
    if host is None:
        raise mcp.Refused("config.json \"host\" isn't an IP address or a host name.")
    try:
        stored = Secrets(paths.data_dir(), use_keyring=cfg.get("keyring", True) is not False).peek("mcp")
    except KeychainUnavailable as e:
        raise mcp.Refused(str(e))                          # say why, not "not paired"
    except Exception:
        stored = None
    sid, _, key = (stored or "").partition(":")
    if not sid or not key:
        raise mcp.Refused(mcp.NOT_PAIRED)
    return mcp.Link("ws://%s:%d/ws" % (host if ":" not in host else "[%s]" % host, port()), sid, key)


def mcp_cmd(args):
    """`statspad mcp`: the MCP server on stdin/stdout (an AI app starts it; see docs/mcp.md).
    `statspad mcp pair [macros]`: a new key for it (view, plus macros if asked); any earlier one stops working."""
    if args and args[0] == "pair":
        perms = ["view"] + [p for p in parse_perms(args[1:]) if p != "view"]
        try:
            r = api("POST", "/pc/api/mcp/pair", {"perms": perms})
        except ApiError as e:
            print(e)
            return 1
        s = r["screen"]
        print("AI client paired as %s (%s). Its key stays on this PC with Statspad's own keys; no client config "
              "needs it." % (s["id"], ", ".join(s["perms"])))
        if not r.get("module_on"):
            print("Turn on \"AI clients (MCP)\" in setup (`statspad setup`) before using it.")
        print("Revoke it any time: statspad revoke %s" % s["id"])
        return 0
    if args:
        print("Usage: statspad mcp | statspad mcp pair [macros]")
        return 2
    from . import mcp
    real_out = sys.stdout.buffer
    sys.stdout = sys.stderr                          # stdout carries only JSON-RPC
    return mcp.serve(mcp_connect, sys.stdin.buffer, real_out)


def screen_cmd(cmd, args):
    if cmd == "revoke" and len(args) == 1:
        return admin_call("/pc/api/screens/revoke", {"id": args[0]}, "Revoked %s. It was disconnected." % args[0])
    if cmd == "rename" and len(args) >= 2:
        return admin_call("/pc/api/screens/rename", {"id": args[0], "name": " ".join(args[1:])}, "Renamed.")
    if cmd == "allow" and len(args) >= 2:
        perms = parse_perms(args[1:])
        return admin_call("/pc/api/screens/perms", {"id": args[0], "perms": perms},
                          "%s may now: %s" % (args[0], ", ".join(perms)))
    print("Usage: statspad revoke ID | rename ID NAME | allow ID view [media] [remote] [macros] [assistant] [admin]")
    return 2


def demo_cmd(args):
    """`statspad demo [--setup | --app]`: made-up data in a temporary folder (statspad/demo.py). --setup starts at
    setup, --app opens the PC's app page. --port N picks the port; --data and --config are ignored, so the demo
    never touches a real install."""
    from . import demo
    if any(a not in ("--setup", "--app") for a in args) or len(set(args)) > 1:
        print("Usage: statspad demo [--setup | --app] [--port N]")
        return 2
    over = paths.env("PORT")
    return demo.run(ports.check(over, "STATSPAD_PORT / --port") if over else demo.DEMO_PORT,
                    setup="--setup" in args, app_page="--app" in args)


OPTIONS = {"--data": "DATA", "--config": "CONFIG", "--port": "PORT"}


def take_options(argv):
    """--data DIR, --config FILE and --port N (also --opt=value), anywhere on the line: they set STATSPAD_* for
    this process and its children. Returns the remaining arguments."""
    rest, it = [], iter(argv)
    for a in it:
        if a == "--no-browser":                        # first run: don't open the setup page in a browser
            os.environ["STATSPAD_NO_BROWSER"] = "1"
            continue
        k, eq, v = a.partition("=")
        if k not in OPTIONS:
            rest.append(a)
            continue
        v = v if eq else next(it, "")
        if not v:
            raise ValueError("%s needs a value" % k)
        if k == "--port":
            ports.check(v, "--port")                   # the same rule as STATSPAD_PORT: 1-65535, never 8765
        os.environ["STATSPAD_" + OPTIONS[k]] = v
    pin_paths()
    return rest


def port_cmd(args):
    """`statspad port`: where it runs and which port is saved. `statspad port reset`: forget the saved port, so the
    next start tries 8790 first (then 8791 ... 8799): the way back after it moved outside the range screens search."""
    if args == ["reset"]:
        cfg = paths.config_path()
        was = ports.forget(cfg)
        if was is False:
            print("Couldn't change %s. Remove its \"port\" line by hand, then restart Statspad." % cfg)
            return 1
        if was:
            print("Forgot port %d. At its next start Statspad tries %d first, then %d to %d (the ports screens "
                  "search by themselves)." % (was, ports.FIRST, ports.FIRST + 1, ports.LAST))
        else:
            print("No port was saved: Statspad already tries %d first, then %d to %d." % (ports.FIRST, ports.FIRST + 1,
                                                                                         ports.LAST))
        r = running()
        if r:
            print("It still runs on port %d until it restarts: the tray menu's Stop server, then Start server%s; or, "
                  "if it runs in a terminal (`statspad run`), Ctrl+C and run it again."
                  % (r["port"], " (or `statspad stop`, then `statspad start`)" if sys.platform == "win32" else ""))
        if paths.env("PORT"):
            print("Note: STATSPAD_PORT / --port is set here, and while it is, Statspad uses exactly that port.")
        return 0
    if args:
        print("Usage: statspad port [reset]")
        return 2
    r = running()
    print("Running on: %s" % ("port %d" % r["port"] if r else "not running"))
    saved = saved_port()
    print("Saved port: %s" % (saved or "none (it tries %d first)" % ports.FIRST))
    return 0


def pin_paths():
    """Make STATSPAD_DATA / STATSPAD_CONFIG (and the old DECK_ names) absolute, from where the command was typed,
    before anything changes directory or hands them on: the supervisor and the server start inside the data folder,
    where a relative path would point one level deeper (proof-relative/proof-relative)."""
    for name in ("DATA", "CONFIG"):
        for key in ("STATSPAD_" + name, "DECK_" + name):
            v = os.environ.get(key)
            if v and not os.path.isabs(v):
                os.environ[key] = os.path.abspath(v)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        argv = take_options(argv)
    except ValueError as e:
        print(e)
        return 2
    cmd, rest = (argv[0], argv[1:]) if argv else ("run", [])
    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if cmd in ("version", "--version"):
        print("statspad", __version__)
        return 0
    fn = {"run": run, "supervise": supervise, "start": start, "stop": stop,
          "status": lambda: shell_status() if shell.installed() else (status(), 0)[1],
          "page": lambda: page_cmd(rest), "path": lambda: path_cmd(rest),
          "autostart": lambda: autostart(rest), "pair": lambda: pair(rest), "screens": screens,
          "revoke": lambda: screen_cmd("revoke", rest), "rename": lambda: screen_cmd("rename", rest),
          "allow": lambda: screen_cmd("allow", rest), "setup": setup_link, "mcp": lambda: mcp_cmd(rest),
          "demo": lambda: demo_cmd(rest), "open": open_cmd, "purge": lambda: purge(rest),
          "update": lambda: update_cmd(rest), "port": lambda: port_cmd(rest)}.get(cmd)
    if not fn:
        print(__doc__)
        return 2
    try:
        return fn() or 0
    except ports.BadPort as e:                             # refused before any socket or URL was made
        print("Statspad: %s." % e)
        return 2
    except Unsupported as e:
        print("Not on this OS yet: %s" % e)
        return 1
    except OSError as e:                                   # e.g. the port list couldn't be read: never "done"
        print("Could not finish: %s" % e)
        return 1
