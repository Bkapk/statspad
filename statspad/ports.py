# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which port the server listens on: Statspad never fails to start because its port is taken.

A tablet's saved home-screen page is tied to its origin (host:port), and the screen's key lives in that origin's
storage, so the port is chosen once and then kept:

- The saved port (config.json "port"; 8790 when there is none) is used when it is free.
- On a later start, if something else holds it, the server waits and tries again for a few seconds with backoff
  (another program, or an earlier Statspad, may be about to let it go).
- Still taken (or on the first run): the next free port in 8790-8799, then any free port the OS gives out.
- The chosen port is saved in config.json, so the next start keeps it. Screens find the new port by themselves:
  mDNS advertises it, and the page's reconnect ladder tries 8790-8799 and the last known port (web/index.html).
- STATSPAD_PORT / --port are strict: that port or nothing, and never saved.
- 8765 is never bound, probed or saved: another app on this PC commonly uses it.

The socket is bound here and handed to aiohttp (run_app(sock=...)), so no other program can take the port between
the check and the start. On Windows it is bound with SO_EXCLUSIVEADDRUSE: without it, Windows lets two programs bind
the same port on different addresses, and the tablet could reach the other one.
"""
import errno
import json
import os
import socket
import time
from pathlib import Path

from .paths import write_atomic

FIRST, LAST = 8790, 8799        # the range screens search when the PC moved
RESERVED = frozenset({8765})    # used by another app on many PCs: never bound, probed or saved
WAIT = (0.25, 0.5, 1.0, 2.0)    # backoff while the saved port is still held (about 4 s in all)
OLD_MAX = 4                     # ports it moved away from, kept for screens still on those origins


class PortTaken(Exception):
    pass


class BadPort(ValueError):
    """A port Statspad must not use: not a whole number in 1-65535, or reserved (8765)."""


def digits(text):
    """A port written as text: 1-5 ASCII digits and nothing else, as an int; else None. str.isdigit() also takes
    "²" or "٨٧٩٠" (int() then fails or reads them), and int() of thousands of digits raises: neither gets that far."""
    if isinstance(text, str) and 1 <= len(text) <= 5 and all("0" <= c <= "9" for c in text):
        return int(text)
    return None


def check(value, what="the port"):
    """The one rule for every port Statspad reads (STATSPAD_PORT, --port, config.json, runtime.json): a whole number
    1-65535 that isn't reserved. Returns it as an int, else raises BadPort before any socket or URL is made. Text
    must be 1-5 ASCII digits (no sign or other scripts' digits); spaces around them are dropped (`set X=8790 `)."""
    p = digits(value.strip(" \t\r\n")) if isinstance(value, str) else value
    if not isinstance(p, int) or isinstance(p, bool) or not 0 < p < 65536:
        shown = repr(value)
        raise BadPort("%s must be a port number from 1 to 65535, not %s" % (
            what, shown if len(shown) <= 24 else shown[:20] + "…(%d characters)" % len(str(value))))
    if p in RESERVED:
        raise BadPort("%s is %d, which is reserved (another app on this PC commonly uses it); Statspad never uses it" % (what, p))
    return p


def candidates(saved=None, first=FIRST, last=LAST):
    """The saved port first, then first..last in order; no repeats and nothing reserved."""
    out = []
    for p in [saved] + list(range(first, last + 1)):
        if isinstance(p, int) and 0 < p < 65536 and p not in RESERVED and p not in out:
            out.append(p)
    return out


def family_of(host):
    return socket.AF_INET6 if ":" in host else socket.AF_INET


def answers_here(port, timeout=0.3):
    """Something on this PC already accepts connections on 127.0.0.1:port (a program that listens on loopback only
    doesn't stop a bind on 0.0.0.0 everywhere)."""
    if port in RESERVED:
        return True                 # never touched: count it as taken
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex(("127.0.0.1", port)) in BUSY
    except socket.timeout:
        return os.name != "nt"      # POSIX: a listener that's slow to answer is still a listener
    except OSError:
        return False
    finally:
        s.close()


# connect_ex results that mean "someone listens here": accepted, and on POSIX also a timeout (macOS lets a full
# backlog time out instead of refusing, and SO_REUSEADDR would then let us bind 0.0.0.0 over that loopback listener).
# Not on Windows: a closed loopback port there retries for ~2 s and times out too, and SO_EXCLUSIVEADDRUSE already
# keeps the port ours.
BUSY = {0} if os.name == "nt" else {0} | {getattr(errno, n) for n in ("EWOULDBLOCK", "EAGAIN", "ETIMEDOUT")
                                          if hasattr(errno, n)}


def bind(host, port):
    """A listening socket on host:port, or None when the port is taken. port 0: the OS picks one."""
    if port in RESERVED:
        return None
    if port and answers_here(port):
        return None
    s = socket.socket(family_of(host), socket.SOCK_STREAM)
    try:
        excl = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if excl is not None:                                 # Windows
            s.setsockopt(socket.SOL_SOCKET, excl, 1)
        else:                                                # POSIX: a restart may reuse a port in TIME_WAIT
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if s.family == socket.AF_INET6 and hasattr(socket, "IPPROTO_IPV6"):
            try:
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            except (OSError, AttributeError):
                pass
        s.bind((host, port))
        s.listen(128)
    except OSError:
        s.close()
        return None
    if s.getsockname()[1] in RESERVED:                       # the OS handed out a reserved port: never keep it
        s.close()
        return None
    s.setblocking(False)
    return s


def choose(host, saved, override=None, wait=WAIT, first=FIRST, last=LAST, sleep=time.sleep, bind=bind):
    """(socket, port, note). saved: the port in config.json (None on the first run: no waiting). override: the
    STATSPAD_PORT/--port value, which is used as is or not at all (PortTaken). note says why the port moved, else ''."""
    if override is not None:
        try:
            override = check(override, "STATSPAD_PORT / --port")      # 0 included: never "any port" here
        except BadPort as e:
            raise PortTaken(str(e))
        s = bind(host, override)
        if s is None:
            raise PortTaken("port %d is in use (it was set with STATSPAD_PORT or --port, so Statspad doesn't pick "
                            "another one)" % override)
        return s, override, ""
    want = saved if isinstance(saved, int) and saved not in RESERVED else None
    if want is not None:
        s = bind(host, want)
        for delay in wait:                                   # the saved port: wait for it a little
            if s is not None:
                break
            sleep(delay)
            s = bind(host, want)
        if s is not None:
            return s, want, ""
    for p in candidates(None, first, last):
        if p == want:
            continue
        s = bind(host, p)
        if s is not None:
            return s, p, _moved(saved, want, p, first)
    for _ in range(5):                                       # all ten taken: any free port
        s = bind(host, 0)
        if s is not None:
            p = s.getsockname()[1]
            return s, p, _moved(saved, want, p, first)
    raise PortTaken("no free port: %d-%d are all in use and the OS gave none" % (first, last))


def _moved(saved, want, got, first):
    if saved in RESERVED:
        return "port %d is reserved (another app on this PC commonly uses it); using port %d" % (saved, got)
    if want is None:
        return "" if got == first else "port %d is in use by another program; using port %d" % (first, got)
    return "port %d is still in use by another program; moved to port %d" % (want, got)


def saved_port(cfg):
    p = cfg.get("port") if isinstance(cfg, dict) else None
    if isinstance(p, str):
        p = digits(p)
    return p if isinstance(p, int) and not isinstance(p, bool) and 0 < p < 65536 else None


def old_ports(cfg):
    """The ports this PC used before it last moved (config.json "old_ports", newest first)."""
    v = cfg.get("old_ports") if isinstance(cfg, dict) else None
    return [p for p in v if isinstance(p, int) and not isinstance(p, bool) and 0 < p < 65536][:OLD_MAX] \
        if isinstance(v, list) else []


def ladder_ports(cfg, own):
    """Pages on these ports may read this PC's /hello across origins (the reconnect ladder, access.ladder_origin):
    its own port, the 8790-8799 range and the ports it moved away from. A page on any other port reads nothing."""
    return ({own} | set(range(FIRST, LAST + 1)) | set(old_ports(cfg))) - RESERVED


def save(cfg_path, port, before=None):
    """Write "port" into config.json and keep everything else (written atomically); before: the port it moved
    away from, kept in "old_ports" so screens still on that origin may ask where it went. False when it can't."""
    p = Path(cfg_path)
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            return False
        if cfg.get("port") == port:
            return True
        cfg["port"] = port
        if before and before != port and before not in RESERVED:
            cfg["old_ports"] = [before] + [o for o in old_ports(cfg) if o not in (before, port)][:OLD_MAX - 1]
        write_atomic(p, json.dumps(cfg, indent=2, ensure_ascii=False))
        return True
    except (OSError, ValueError):
        return False


def forget(cfg_path):
    """`statspad port reset`: drop the saved port from config.json, so the next start tries 8790 first (then 8791 ...
    8799, the ports screens search), as on the first run. The forgotten port goes to the front of "old_ports", so a
    screen still on that origin may ask where the PC went. Returns the port it forgot (None: none was saved), or
    False when config.json can't be read or written."""
    p = Path(cfg_path)
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            return False
        if "port" not in cfg:
            return None
        was = saved_port(cfg)
        del cfg["port"]
        if was and was not in RESERVED:
            cfg["old_ports"] = [was] + [o for o in old_ports(cfg) if o != was][:OLD_MAX - 1]
        write_atomic(p, json.dumps(cfg, indent=2, ensure_ascii=False))
        return was
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return False


# ---------- runtime.json: where the running server is (not a preference; config.json "port" is) ----------
RUNTIME = "runtime.json"


def runtime_write(data_dir, port, device_id, version, pid=None):
    """The running server writes this once it listens; False when it can't."""
    p = Path(data_dir) / RUNTIME
    body = {"port": port, "pid": pid or os.getpid(), "id": device_id, "version": version, "started": int(time.time())}
    try:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(body), encoding="utf-8")
        os.replace(tmp, p)
        return True
    except OSError:
        return False


def runtime_clear(data_dir, pid=None):
    """Remove runtime.json if this process (pid) wrote it: a newer server's file is left alone."""
    p = Path(data_dir) / RUNTIME
    r = runtime_read(data_dir)
    if r is None or r["pid"] == (pid or os.getpid()):
        try:
            p.unlink()
        except OSError:
            pass


def runtime_read(data_dir):
    """{"port", "pid", "id", "version"} from runtime.json when it is well formed and its port passes check(), else
    None. Whether that process still runs and answers is the caller's question."""
    try:
        r = json.loads((Path(data_dir) / RUNTIME).read_text(encoding="utf-8"))
        port = check(r.get("port"), "runtime.json port")
    except (OSError, ValueError, AttributeError):        # BadPort is a ValueError
        return None
    pid = r.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    return {"port": port, "pid": pid, "id": r.get("id") if isinstance(r.get("id"), str) else None,
            "version": r.get("version") if isinstance(r.get("version"), str) else None}
