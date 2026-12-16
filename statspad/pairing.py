# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pairing and trust: which screens may connect, and what each one may do.

How a screen gets in:
  1. On the PC (setup, the app, `statspad pair`) the server makes a pairing offer: a 6-digit code and a one-time
     128-bit link token. The QR is a link /p#t=<token>&... with the token in the URL fragment, which never reaches a
     server log. Both live 10 minutes and work once (either one ends the offer); "New link" and closing the last
     pairing view cancel them, and the token also dies 5 minutes after no view asked for it any more (a view that was
     killed, not closed). Every pairing view (setup, the app, the CLI) shows the same offer: each registers as a
     viewer, and one that shows an older offer than the server's moves to the current one. The token stays in memory.
  2a. Link: the screen's page proves it has the token (POST /pair/link with HMAC(token, nonce), never the token)
     and gets its screen id and its key wrapped with the token, at once, with default permissions; the PC shows
     "<name> paired · Undo" until dismissed. A request as in 2b instead when "Ask me before a new device joins" is
     on, for the first-run owner, and for an offer made from a screen (its token crossed the network).
  2b. Code: the screen sends the code with a name for itself. That only creates a *request*, with a 4-digit check
     number that both the screen and the PC show, so the owner approves the screen they are holding.
  3. The PC approves or denies the request. On approval the screen collects its screen id and key (128 bit), once.
     That (or 2a's answer) is the only time the key crosses the network.
  4. Signing in is challenge-response: the server sends a fresh nonce, the screen answers HMAC(key, "auth|" + nonce).
     A captured sign-in can't be replayed. The server stores no key: it derives each one from a secret pepper in the
     OS keychain and a random per-screen salt in pairing.json, so pairing.json alone gives nothing away.
  5. Before the screen carries its key to a new address (the PC's IP changed), that address must prove it is this
     PC: HMAC(HMAC(key, "proof"), nonce|host|port) for the host the screen asked. The PC signs only for its own
     addresses and names, so a LAN device can't relay the question to the real PC and pass its answer off as its own.
  6. Handoff to the iOS Home Screen app (which keeps its own storage, apart from Safari): a paired Safari tab asks
     over its signed-in WebSocket for a handoff and gets only a fresh nonce; both sides derive h = HMAC(its key,
     "handoff|" + nonce), so no secret crosses the network. The tab puts #h=&n=&s= into the page address, which the
     Home Screen icon then takes. The new app proves it has h (POST /pair/resume with HMAC(h, "resume|" + nonce + "|"
     + its own nonce), never h) and gets a NEW screen with the same permissions, its key wrapped with h; after that
     screen's first sign-in the Safari screen is revoked. The nonce lives in memory for 2 minutes, for one screen, one
     address and one use.

Each screen has permissions: view (see everything, plus to-dos), media (playback, volume, sound output), remote
(trackpad, keyboard text, window focus, clipboard), macros (the buttons from config.json, also when the assistant
presses them), assistant (ask, the PC's mic, conversation mode, spoken replies) and admin (change Settings and the
Home layout). New screens get view + media; the rest are off until allowed.

Wrong codes and wrong sign-ins are rate-limited per address; wrong codes also in total, with a short lockout so a
stranger can't lock pairing for long. A revoked screen is dropped at once, including its open connections (the
server registers a callback for that).
"""
import base64
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import time
import uuid
from pathlib import Path

from . import paths

PERMS = ("view", "media", "remote", "macros", "assistant", "admin")
DEFAULT_PERMS = ("view", "media")
# An AI client on this PC (`statspad mcp`, docs/mcp.md) is a screen of kind "mcp": it may read (view) and press
# macros, never more. Its tools need nothing else.
MCP_PERMS = ("view", "macros")
KINDS = ("screen", "mcp")
CODE_TTL = 600                   # s a pairing code (and the link token made with it) is valid
LINK_IDLE = 300                  # s the link token outlives the last pairing view that stopped asking (they poll
#                                  every 1-2 s; a closed view leaves at once, this is for one that was killed or hidden
#                                  while the phone installs the app; CODE_TTL still caps it)
MAX_VIEWS = 16                   # pairing views (pages, CLI runs) one offer keeps track of
REQUEST_TTL = 120                # s a request waits for the PC's decision (and for the screen to collect its key)
CODE_MAX_FAILS = 10              # wrong guesses (from anywhere) before the current code is thrown away
MAX_PENDING = 5
HANDOFF_TTL = 120                # s a Safari-to-Home-Screen handoff nonce is valid
HANDOFF_SUFFIX = " (Home Screen)"
MAX_SCREENS = 64
NAME_MAX = 40
KEYRING_SERVICE = "Statspad"


NONCE = re.compile(r"[0-9a-f]{32}")
VIEW = re.compile(r"[A-Za-z0-9_-]{1,64}")


def hmac_hex(key, msg):
    return hmac.new(key.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def wrap(key, token, nonce):
    """A new screen's key for a screen that paired by link: XOR HMAC(token, "wrap|" + nonce), as hex. Only the page
    that holds the token (it never crossed the network) can unwrap it."""
    pad = bytes.fromhex(hmac_hex(token, "wrap|" + nonce))
    return bytes(a ^ b for a, b in zip(key.encode("ascii"), pad)).hex()


def proof_key(key):
    """The screen and the PC both derive it from the key; the page has the same function in JavaScript."""
    return hmac_hex(key, "proof")


def clean_name(name, fallback="Screen"):
    s = " ".join(str(name or "").split())[:NAME_MAX]
    s = "".join(c for c in s if c.isprintable())
    return s or fallback


def clean_perms(perms):
    if not isinstance(perms, (list, tuple)) or not all(isinstance(p, str) for p in perms):
        raise ValueError("perms must be a list of %s" % ", ".join(PERMS))
    bad = [p for p in perms if p not in PERMS]
    if bad:
        raise ValueError("unknown permission %r" % bad[0])
    out = [p for p in PERMS if p in perms]
    if "view" not in out:
        raise ValueError("every screen needs view")
    return out


# ---------- secrets: the OS keychain (the PC's own keys may fall back to a private file; the user's never do) ----------
USER_SECRETS = ("calendar_url", "key_openai", "key_anthropic")      # what the user types in: keychain only
# every keychain entry Statspad makes per data folder (`statspad purge` deletes them all; tests check the list)
ALL_SECRETS = ("pepper", "admin", "mcp") + USER_SECRETS


def _os():
    """This OS's adapter, for the keychain's name in messages (keyring itself picks the backend)."""
    from . import platform
    return platform.features()


class NoKeychain(Exception):
    def __init__(self):
        super().__init__("No working keychain on this PC (%s), and Statspad never keeps a calendar link or API key "
                         "in a file. Turn the keychain on to save it." % _os().KEYCHAIN)


READ_TRIES = 3
READ_RETRY_WAIT = 0.5            # s between keychain read attempts


class KeychainUnavailable(Exception):
    def __init__(self, cause=None):
        osf = _os()
        super().__init__("The keychain (%s) couldn't be read (%s). Statspad stopped rather than make new keys, "
                         "which would unpair every screen. Try again in a moment, or sign out and back in to %s."
                         % (osf.KEYCHAIN, type(cause).__name__, osf.NAME))


class KeysUnreadable(KeychainUnavailable):
    """macOS: the PC's own keys can't be read or kept private, or one of them is damaged. Treated like a keychain
    read error: stop, never make new keys over them."""

    def __init__(self, file, cause=None, problem=None):
        Exception.__init__(self, "%s %s. Statspad stopped rather than make new keys, which would unpair every screen."
                           % (file, problem or "couldn't be read privately (%s)" % type(cause).__name__))


def _usable_key(name, v):
    """True for a value Statspad could have made: 64 hex characters; for the AI client's, "<screen id>:<key>" as
    add_screen() and key_of() make them ("s" and 16 hex; 22 URL-safe base64 characters)."""
    form = "s[0-9a-f]{16}:[A-Za-z0-9_-]{22}" if name == "mcp" else "[0-9a-fA-F]{64}"
    return isinstance(v, str) and re.fullmatch(form, v) is not None


def _open_to_others(path):
    """True when group or others can get into `path`. Windows has no such bits (it reports 0o777 whatever the
    folder's access list says), so there it is never true."""
    return os.name == "posix" and bool(os.stat(path).st_mode & 0o077)


class Secrets:
    """Secrets kept in the OS keychain through `keyring` (Windows Credential Manager, macOS Keychain, Secret Service),
    one entry per data folder.
    - The PC's own random keys (the key pepper, the admin key): if no keychain works, or STATSPAD_KEYRING=off, they
      go to .secrets.json in the data folder instead (created 0600; on Windows the per-user profile's ACL).
    - What the user enters (USER_SECRETS: the calendar link, API keys): keychain only. Without one, put() raises
      NoKeychain and the feature can't be saved; a file is never read or written for them.
    - import_file() (server start): an existing .secrets.json moves into a working keychain and is deleted.
    macOS (keys_in_file) is different, because the keychain asks for the login password again after every update:
    - The PC's own keys live only in .secrets.json (0600, in a 0700 data folder). A key the file lacks is copied from
      the keychain once, where an older version kept it; the keychain entry stays (`statspad purge` deletes it). A
      new one is made only when neither has it: a damaged value, or a folder that can't be made private, raises
      KeysUnreadable, and a keychain that fails to start raises KeychainUnavailable (one that is turned off on
      purpose is not asked). An AI client key listed as "" is gone for good and the keychain isn't asked again.
    - What the user enters stays keychain only, and each is read at most once per process ("not set" included).
    - import_file() moves only the user's entries into the keychain and leaves the PC's own keys in the file."""

    def __init__(self, data_dir, use_keyring=True):
        self.dir = Path(data_dir)
        self.file = self.dir / ".secrets.json"
        self.account = hashlib.sha256(str(self.dir.resolve()).lower().encode()).hexdigest()[:12]
        self.keyring = None
        self.keyring_error = None                          # the keychain was wanted but doesn't work: why
        if use_keyring and os.environ.get("STATSPAD_KEYRING", "").lower() not in ("0", "off", "file", "no"):
            try:
                import keyring
                from keyring.backends import fail
                backend = keyring.get_keyring()
                if isinstance(backend, fail.Keyring):
                    self.keyring_error = RuntimeError("no usable keychain backend")
                else:
                    self.keyring = keyring
            except Exception as e:
                self.keyring_error = e
        self.where = "keychain" if self.keyring else "file"
        self.cache = {}
        self.keys_in_file = _os().OWN_KEYS_IN_FILE

    def get(self, name):
        if name in self.cache:
            return self.cache[name]
        v = self._read(name)
        if not v:
            v = secrets.token_hex(32)
            self._write(name, v)
        self.cache[name] = v
        return v

    def _own(self, name):
        """True when this name lives in the file even though a keychain works (macOS, the PC's own keys)."""
        return self.keys_in_file and name not in USER_SECRETS

    def _read(self, name):
        if self._own(name):
            data = self._own_data()
            if name in data:
                v = data[name]
                if name == "mcp" and v == "":
                    return None                            # revoked, or there never was one
                if not _usable_key(name, v):
                    raise KeysUnreadable(self.file, problem="holds a damaged \"%s\" key" % name)
                return v
            if not self.keyring:
                if self.keyring_error:                     # an older version's key may be in there
                    raise KeychainUnavailable(self.keyring_error)
                return None
            # the one-time copy from the keychain. A read error raises and writes nothing, so it is tried again.
            v = self._keychain_read(name)
            if v is None or (name == "mcp" and v == ""):
                if name == "mcp":
                    self._file_put(name, "")               # most PCs have no AI client: don't ask again
                return None
            if not _usable_key(name, v):
                raise KeysUnreadable("The keychain", problem="holds a damaged \"%s\" key" % name)
            self._file_put(name, v)
            return v
        if self.keyring:
            return self._keychain_read(name)
        if name in USER_SECRETS:
            return None
        try:
            return json.loads(self.file.read_text(encoding="utf-8")).get(name)
        except (OSError, ValueError, AttributeError):
            return None

    def _keychain_read(self, name):
        # "not found" is None; an error is not "not found": retry briefly, then give up loudly. Never fall back
        # to a file or a new value here: a fresh pepper would silently unpair every screen.
        err = None
        for i in range(READ_TRIES):
            try:
                return self.keyring.get_password(KEYRING_SERVICE, "%s@%s" % (name, self.account))
            except Exception as e:
                err = e
                if i + 1 < READ_TRIES:
                    time.sleep(READ_RETRY_WAIT)
        raise KeychainUnavailable(err)

    def _write(self, name, value):
        if self._own(name):
            self._file_put(name, value)
            return
        if self.keyring:
            try:
                self.keyring.set_password(KEYRING_SERVICE, "%s@%s" % (name, self.account), value)
                return
            except Exception as e:
                self.keyring, self.where, self.keyring_error = None, "file", e
        if name in USER_SECRETS:
            raise NoKeychain()
        self._file_put(name, value)

    def _file_put(self, name, value):
        data = self._own_data() if self.keys_in_file else self._file_data()
        data[name] = value
        self._file_save(data)

    def _own_data(self):
        """macOS: the file's keys, after taking away any group or world access. No file is empty; one that can't be
        read, parsed or made private raises KeysUnreadable, so it is never overwritten with new keys."""
        if self.dir.is_dir():
            self._private_dir()
        try:
            if os.stat(self.file).st_mode & 0o077:
                os.chmod(self.file, 0o600)
            d = json.loads(self.file.read_text(encoding="utf-8"))
            if not isinstance(d, dict):
                raise ValueError("not an object")
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            raise KeysUnreadable(self.file, e)
        return d

    def _private_dir(self):
        """macOS: the data folder is the owner's alone. If it is still open to others afterwards (the chmod was
        denied, or did nothing), raise: no key is read from or written to such a folder."""
        if not self.keys_in_file:
            return
        denied = None
        try:
            os.chmod(self.dir, 0o700)
        except OSError as e:
            denied = e                                     # fine if the folder is already private
        try:
            exposed = _open_to_others(self.dir)
        except OSError as e:
            raise KeysUnreadable(self.dir, e)
        if exposed:
            raise KeysUnreadable(self.dir, denied, "is open to other users of this Mac and couldn't be made private"
                                 + (" (%s)" % type(denied).__name__ if denied else ""))

    def _file_data(self):
        try:
            d = json.loads(self.file.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _file_save(self, data):
        """Created private from the first byte (0600 on macOS/Linux; on Windows the per-user profile's ACL), and on
        disk before it replaces the old file: a power cut leaves the old keys or the new ones, never an empty file."""
        self.dir.mkdir(parents=True, exist_ok=True)
        self._private_dir()
        tmp = self.file.with_suffix(".tmp")
        try:
            os.unlink(tmp)
        except OSError:
            pass
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps(data).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.file)
        if os.name != "nt":                                # the rename itself (Windows can't open a folder)
            try:
                d = os.open(self.dir, os.O_RDONLY)
                try:
                    os.fsync(d)
                finally:
                    os.close(d)
            except OSError:
                pass                                       # a file system that can't: the file is saved anyway

    def peek(self, name):
        """A stored secret, or None (never creates one). For what the user enters: links and API keys."""
        if name not in self.cache:
            try:
                v = self._read(name)
            except KeychainUnavailable:
                if self._own(name):
                    raise                                  # the PC's own key: unreadable is never "not set"
                return None                                # shows as "not set" for now; nothing is created
            if not v:
                if self.keys_in_file and self.keyring and name in USER_SECRETS:
                    self.cache[name] = None                # macOS: "not set" is an answer; don't ask again
                return None
            self.cache[name] = v
        return self.cache[name]

    def put(self, name, value):
        if name in USER_SECRETS and self.where != "keychain":
            raise NoKeychain()
        self._write(name, value)
        self.cache[name] = value

    def import_file(self):
        """At server start. Moves an existing .secrets.json into a working keychain (an entry the keychain already
        has wins: it is the one in use) and deletes the file. Without a keychain the file stays. On macOS only the
        user's entries move; the PC's own keys stay in the file. Returns a note for the console, or None."""
        if not self.file.exists():
            return None
        data = self._own_data() if self.keys_in_file else self._file_data()
        user = sorted(n for n in data if n in USER_SECRETS)
        if not self.keyring:
            if user:
                return ("Warning: %s holds a calendar link or API key from an older version. There is no working "
                        "keychain, so Statspad doesn't use it; turn the keychain on (it is then moved there) or "
                        "delete the file." % self.file)
            return None
        moving = {n: data[n] for n in user} if self.keys_in_file else data
        if not moving:
            return None
        try:
            for name, value in moving.items():
                if isinstance(value, str) and value:
                    user_name = "%s@%s" % (name, self.account)
                    if not self.keyring.get_password(KEYRING_SERVICE, user_name):
                        self.keyring.set_password(KEYRING_SERVICE, user_name, value)
            kept = {n: v for n, v in data.items() if n not in moving}
            if kept:
                self._file_save(kept)
            else:
                os.unlink(self.file)
        except Exception as e:
            return "Warning: couldn't move %s into the keychain (%s); it was left in place." % (
                self.file, type(e).__name__)
        self.cache.clear()
        return "Moved %d secret(s) from %s into the keychain%s." % (
            len(moving), self.file.name, "" if kept else " and deleted the file")

    def drop(self, name):
        self.cache.pop(name, None)
        if self._own(name):
            self._file_put(name, "")                       # "" so an old keychain copy is never read back
            return
        if self.keyring:
            try:
                self.keyring.delete_password(KEYRING_SERVICE, "%s@%s" % (name, self.account))
            except Exception:
                pass
        data = self._file_data()
        if name in data:
            del data[name]
            self._file_save(data)

    def forget_all(self):
        """`statspad purge`: deletes every keychain entry of this data folder (ALL_SECRETS), each checked
        afterwards. Returns (deleted names, problems); the private file goes with the data folder."""
        gone, problems = [], []
        self.cache.clear()
        if not self.keyring:
            return gone, problems
        for name in ALL_SECRETS:
            user = "%s@%s" % (name, self.account)
            try:
                if self.keyring.get_password(KEYRING_SERVICE, user) is None:
                    continue
                self.keyring.delete_password(KEYRING_SERVICE, user)
                if self.keyring.get_password(KEYRING_SERVICE, user) is not None:
                    problems.append("%s: still in the keychain after deleting it" % name)
                else:
                    gone.append(name)
            except Exception as e:
                problems.append("%s: %s" % (name, type(e).__name__))
        return gone, problems


# ---------- rate limiting ----------
class Limiter:
    """Counts failures per key (an address, or "*" for everyone) in a sliding window. Too many locks that key out;
    each new lockout in a row doubles, up to max_lock."""

    def __init__(self, max_fails, window, lock, max_lock=None, clock=time.time):
        self.max, self.window, self.lock, self.max_lock, self.clock = max_fails, window, lock, max_lock or lock, clock
        self.fails, self.until, self.strikes = {}, {}, {}

    def blocked(self, who):
        left = self.until.get(who, 0) - self.clock()
        return max(0, int(left + 0.999))

    def fail(self, who):
        now = self.clock()
        f = [t for t in self.fails.get(who, []) if now - t < self.window] + [now]
        self.fails[who] = f
        if len(f) >= self.max:
            s = self.strikes.get(who, 0)
            self.until[who] = now + min(self.max_lock, self.lock * (2 ** s))
            self.strikes[who] = s + 1
            self.fails[who] = []
        if len(self.fails) > 4096:                          # never grows without bound
            for k in [k for k, v in self.fails.items() if not v or now - v[-1] > self.window][:2048]:
                self.fails.pop(k, None)

    def ok(self, who):
        self.fails.pop(who, None)
        self.strikes.pop(who, None)


# ---------- the store ----------
class Pairing:
    def __init__(self, data_dir, secret_store=None, clock=time.time, device_name=None):
        self.dir = Path(data_dir)
        self.file = self.dir / "pairing.json"
        self.secrets = secret_store or Secrets(self.dir)
        self.clock = clock
        self.code = None                                    # {"code", "expires", "fails", "offer"}
        self.link = None                                    # {"token", "expires", "approve", "offer", "views"}: memory
        #                                                     only; views: {view id: last time it asked}
        self.joined = []                                    # paired by link lately: [{id, name, ip, at, offer}]
        self.handoffs = {}                                  # nonce -> {sid, ip, expires}: memory only, one per screen
        self.requests = {}                                  # rid -> request
        self.decided = []                                   # lately decided: [{request, offer, status, screen, at}]
        self.on_revoke = []                                 # callbacks(screen_id)
        self.code_ip = Limiter(5, 600, 600, 3600, clock)     # wrong codes per address
        self.code_all = Limiter(30, 600, 60, 60, clock)      # everyone together: 60 s at most, so a stranger
        #                                                      can't keep pairing locked (each code still dies
        #                                                      after 10 wrong guesses)
        self.key_ip = Limiter(10, 60, 60, 3600, clock)       # wrong sign-ins per address
        self._seen_saved = {}
        data = self._load()
        dev = data.get("device") or {}
        self.device = {"id": dev.get("id") or uuid.uuid4().hex[:16],
                       "name": clean_name(dev.get("name") or device_name or socket.gethostname(), "PC")}
        # screens from a W2 pre-release stored a key hash instead of a salt; they can't sign in and must re-pair
        self.screens = {s["id"]: s for s in data.get("screens", [])
                        if isinstance(s, dict) and s.get("id") and isinstance(s.get("salt"), str)}
        self.ask_first = data.get("ask_first") is True       # "Ask me before a new device joins" (default off)
        if not data.get("device"):
            self.save()

    # -- persistence --
    def _load(self):
        """Only a missing file means a fresh start; an unreadable or damaged one raises, so it is never overwritten
        with a new device id (which would unpair every screen)."""
        damaged = "is damaged: restore it from a backup, or delete it and pair the screens again"
        try:
            text = self.file.read_text(encoding="utf-8")
            if not text.strip():                          # 0.9.1's unsynced save could leave an empty file: no data lost
                return {}
            d = json.loads(text)
        except FileNotFoundError:
            return {}
        except ValueError:
            raise KeysUnreadable(self.file, problem=damaged)
        except OSError as e:
            raise KeysUnreadable(self.file, e)
        if not isinstance(d, dict):
            raise KeysUnreadable(self.file, problem=damaged)
        return d

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        paths.write_atomic(self.file, json.dumps({"device": self.device, "screens": list(self.screens.values()),
                                                  "ask_first": self.ask_first}, indent=1))

    def key_of(self, s):
        """A screen's key, derived from the pepper (keychain) and its salt (pairing.json). Never stored."""
        d = hmac.new(bytes.fromhex(self.secrets.get("pepper")), ("key:%s:%s" % (s["id"], s["salt"])).encode(),
                     hashlib.sha256).digest()
        return base64.urlsafe_b64encode(d[:16]).decode().rstrip("=")      # 128 bit, 22 characters

    def proof(self, sid, nonce, host, port):
        """This PC's answer to "are you the PC I paired with, at host:port?" (see step 5 above), or None."""
        s = self.screens.get(sid) if isinstance(sid, str) else None
        if not s or not isinstance(nonce, str) or not NONCE.fullmatch(nonce):
            return None
        return hmac_hex(proof_key(self.key_of(s)), "%s|%s|%s" % (nonce, host, port))

    # -- codes and requests --
    def _expire(self):
        now = self.clock()
        if self.code and now >= self.code["expires"]:
            self.code = None
        if self.link:
            views = self.link["views"]
            for v in [v for v, t in views.items() if now - t > LINK_IDLE]:
                del views[v]                                # a view that stopped asking (killed, not closed)
            if self.link.get("perms_by"):                   # its terminals were killed: as in leave
                self._perms_held(self.link["perms_by"] & set(views))
            if now >= self.link["expires"] or not views:
                self.cancel_code()                          # expired, or no pairing view shows it: code and link
        self.decided = [d for d in self.decided if now - d["at"] < REQUEST_TTL]
        for n in [n for n, h in self.handoffs.items() if now >= h["expires"] or h["sid"] not in self.screens]:
            del self.handoffs[n]
        for rid in [r for r, q in self.requests.items() if now >= q["expires"]]:
            del self.requests[rid]
        self.joined = [j for j in self.joined if j["id"] in self.screens]

    @staticmethod
    def _view(view):
        return view if isinstance(view, str) and VIEW.fullmatch(view) else "-"

    def new_code(self, approve=False, fresh=True, view=None, perms=None):
        """The pairing offer for a pairing view: a 6-digit code (typed, or the iOS 9 fallback) and a 128-bit link
        token (the QR), with an id ("offer") the views compare.
        - fresh=True ("New link"): a new offer; any earlier code and token stop working, in every view.
        - fresh=False (a view opens, or its offer ran out): the offer that is live now, if there is one, so setup, the
          app and the CLI never cancel each other's QR; else a new one.
        approve=True: a link pairing needs the PC's Approve click too (an offer made from a screen, whose token
        crossed the network; or `statspad pair` with permissions). It sticks to the offer once any view
        asked for it. perms (`statspad pair view remote`): the permissions a screen that uses this offer asks for;
        they too stick, imply approve, and every pairing view shows them on the request and grants them on Approve
        (decide), and the terminal hears the decision made elsewhere (decided). The token lives only in memory,
        only while some view asks for it (pending), and is never in a response but this one."""
        want = clean_perms(list(perms)) if perms is not None else None     # a bad one: ValueError, nothing changed
        self._expire()
        now, view = self.clock(), self._view(view)
        reuse = fresh is False and self.link and self.code and self.code.get("offer") == self.link["offer"]
        lk = self.link
        if reuse and want is not None and (lk.get("perms_by") or set()) - {view} and lk["perms"] != want:
            # two `statspad pair` runs asking for different permissions on one offer: the first one's stand
            raise ValueError("Another `statspad pair` is waiting with %s. Use the same permissions, or stop it first."
                             % ", ".join(lk["perms"]))
        if not reuse:
            offer = secrets.token_hex(6)
            self.code = {"code": "%06d" % secrets.randbelow(10 ** 6), "expires": now + CODE_TTL, "fails": 0,
                         "offer": offer}
            self.link = {"token": secrets.token_urlsafe(16), "expires": now + CODE_TTL, "approve": False,
                         "offer": offer, "views": {}, "perms": None}
        lk = self.link
        if want is not None:
            # until the last terminal that asked for them leaves (leave, _expire)
            by = (lk.get("perms_by") or set()) if lk["perms"] == want else set()
            lk["perms"], lk["perms_by"] = want, by | {view}
        lk["approve"] = lk["approve"] or approve is True or lk["perms"] is not None
        self._see(view, now)                                # only here does a view join (keep refreshes it)
        return {"code": self.code["code"], "token": lk["token"], "offer": lk["offer"], "approve": lk["approve"],
                "perms": lk["perms"], "expires_in": max(1, int(min(lk["expires"], self.code["expires"]) - now + 0.999))}

    def _see(self, view, now):
        views = self.link["views"]
        views[view] = now
        while len(views) > MAX_VIEWS:                       # never grows without bound: the oldest goes
            del views[min(views, key=views.get)]

    def keep(self, view, offer):
        """A pairing view asks (it polls every 1-2 s) and shows `offer`: keep that offer alive for it. Only a view
        that joined (new_code) and hasn't left: a late poll from a view that just left doesn't bring it back.
        A view that shows an older offer, or was dropped, keeps nothing alive; it (re)joins with new_code(fresh=False).
        Returns the live offer's id if this view holds it, else None."""
        self._expire()
        view = self._view(view)
        if self.link and isinstance(offer, str) and offer == self.link["offer"] and view in self.link["views"]:
            self.link["views"][view] = self.clock()
            return offer
        return None

    def leave(self, view):
        """A pairing view closed (left the page, hid, quit). The offer ends with the last one."""
        self._expire()
        if self.link:
            view = self._view(view)
            self.link["views"].pop(view, None)
            if self.link.get("perms_by"):                   # a terminal that asked for them stopped
                self._perms_held(self.link["perms_by"] - {view})
            if not self.link["views"]:
                self.cancel_code()

    def _perms_held(self, by):
        """The terminals still asking for the offer's permissions. None left: setup and the app no longer grant
        them (approve stays on)."""
        self.link["perms_by"] = by
        if not by:
            self.link["perms"] = None

    def offer(self):
        """The live offer's id, or None."""
        self._expire()
        return self.link["offer"] if self.link else None

    def cancel_code(self):
        """"New link", a pairing, or the last view closed: the code and the token both stop working."""
        self.code = self.link = None

    def _full(self):
        if len(self.screens) >= MAX_SCREENS:                # before an offer is used, not a 500 after it
            return 409, {"error": "full", "message": "This PC has too many paired screens. Remove one on the PC first."}
        return None

    def _locked(self, ip):
        wait = max(self.code_ip.blocked(ip), self.code_all.blocked("*"))
        if wait:
            return 429, {"error": "Too many wrong codes. Try again in %d s." % wait, "retry": wait}
        return None

    def _wrong_code(self, ip):
        self.code_ip.fail(ip)
        self.code_all.fail("*")
        if self.code:
            self.code["fails"] += 1
            if self.code["fails"] >= CODE_MAX_FAILS:
                self.code = None                            # too many guesses: the PC has to show a new code

    def _too_many_pending(self):
        if len([q for q in self.requests.values() if q["status"] == "pending"]) >= MAX_PENDING:
            return 429, {"error": "Too many screens waiting on the PC", "retry": 30}
        return None

    def submit(self, code, name, ip):
        """A screen sends a code. Returns (status, body): 200 with a request id, or an error status."""
        self._expire()
        refused = self._locked(ip)
        if refused:
            return refused
        if not isinstance(code, str) or not self.code or \
                not hmac.compare_digest(code.strip().encode()[:12], self.code["code"].encode()):
            self._wrong_code(ip)
            return 403, {"error": "Wrong or expired code"}
        refused = self._too_many_pending() or self._full()
        if refused:
            return refused
        offer = self.code.get("offer")
        perms = self.link["perms"] if self.link and self.link["offer"] == offer else None
        self.cancel_code()                                  # single use (the offer's link token too)
        self.code_ip.ok(ip)
        return 200, self._request(name, ip, offer=offer, perms=perms)

    def submit_link(self, nonce, mac, name, ip, need_click=False):
        """A screen opened the PC's pairing link. It never sends the token: it sends a fresh nonce of its own and
        HMAC(token, "link|" + nonce), and gets its key back XOR-wrapped with HMAC(token, "wrap|" + nonce), so a
        passive listener on the LAN learns neither (strongly recommended). Returns (status, body).
        - No click (ask-first off, an offer made on the PC, need_click False): 200 {"status": "approved", screen,
          device, "wrapped"} at once, with default permissions only, and the screen is listed in
          `joined` until the PC dismisses it ("<name> paired · Undo").
        - Otherwise 200 {"status": "pending", request, check}: the PC approves, as for a code.
        A wrong answer counts against the address only: a 128-bit token can't be guessed, so it isn't burned and
        the shared "*" lockout isn't fed, or any LAN device could keep pairing locked."""
        self._expire()
        wait = self.code_ip.blocked(ip)
        if wait:
            return 429, {"error": "Too many wrong tries. Try again in %d s." % wait, "retry": wait}
        ok = self.link is not None and isinstance(nonce, str) and NONCE.fullmatch(nonce) is not None and \
            isinstance(mac, str) and len(mac) == 64 and \
            hmac.compare_digest(mac.lower().encode(), hmac_hex(self.link["token"], "link|" + nonce).encode())
        if not ok:
            self.code_ip.fail(ip)
            return 403, {"error": "used",
                         "message": "This pairing link was already used or has expired. Show a new one on the PC."}
        click = need_click or self.ask_first or self.link["approve"]
        refused = (self._too_many_pending() if click else None) or self._full()   # both before the token is used
        if refused:
            return refused
        token, offer, perms = self.link["token"], self.link["offer"], self.link["perms"]
        self.cancel_code()                                  # used before anything else; the offer's code dies too
        self.code_ip.ok(ip)
        if click:                                           # the key comes back wrapped too (collect)
            return 200, dict(self._request(name, ip, link={"token": token, "nonce": nonce}, offer=offer,
                                           perms=perms), status="pending")
        key, s = self.add_screen(name, None, ip)           # default permissions; the request can't ask for more
        self.joined = self.joined[-19:] + [{"id": s["id"], "name": s["name"], "ip": ip, "at": int(self.clock()),
                                            "offer": offer}]
        return 200, {"status": "approved", "wrapped": wrap(key, token, nonce), "screen": s, "device": self.device}

    def recent(self):
        """Screens that paired by link (no click) and the PC hasn't dismissed yet, newest first."""
        self._expire()
        return [dict(j) for j in reversed(self.joined)]

    def dismiss(self, sid):
        self.joined = [j for j in self.joined if j["id"] != sid]

    def set_ask_first(self, on):
        self.ask_first = on is True
        self.save()

    def _request(self, name, ip, link=None, offer=None, perms=None):
        rid = secrets.token_urlsafe(24)
        check = "%04d" % secrets.randbelow(10 ** 4)          # shown on the screen and on the PC: approve a match
        self.requests[rid] = {"id": rid[:8], "rid": rid, "name": clean_name(name), "ip": ip, "check": check,
                              "created": self.clock(), "expires": self.clock() + REQUEST_TTL, "status": "pending",
                              "offer": offer, "perms": perms}
        if link:
            self.requests[rid]["link"] = link
        return {"request": rid, "check": check, "expires_in": REQUEST_TTL}

    def pending(self, view=None, offer=None):
        """Requests waiting for the PC. Only the PC's pairing views ask (admin or setup API): with their view id and
        the offer they show, which keeps that offer alive (keep)."""
        self._expire()
        self.keep(view, offer)
        return [{"id": q["id"], "name": q["name"], "ip": q["ip"], "check": q["check"],
                 "age": int(self.clock() - q["created"]), "offer": q.get("offer"), "perms": q.get("perms")}
                for q in self.requests.values() if q["status"] == "pending"]

    def decide(self, short_id, approve, perms=None):
        """The PC's answer to a request (by its short id). Returns the new screen (without key) or None. perms None:
        the ones its offer asked for (`statspad pair view remote`), else the defaults. The outcome is kept a while
        in `decided`, so the terminal that showed the offer hears a decision made in setup or the app."""
        self._expire()
        q = next((q for q in self.requests.values() if q["id"] == short_id and q["status"] == "pending"), None)
        if not q:
            raise KeyError("no such request (it may have expired)")
        if not approve:
            q["status"] = "denied"
            self._decided(q, None)
            return None
        key, s = self.add_screen(q["name"], perms if perms is not None else q.get("perms"), q["ip"])
        q.update(status="approved", key=key, screen=s["id"], expires=self.clock() + REQUEST_TTL)
        self._decided(q, s)
        return s

    def _decided(self, q, s):
        self.decided = self.decided[-19:] + [{"request": q["id"], "offer": q.get("offer"), "at": int(self.clock()),
                                              "status": "approved" if s else "denied", "screen": s}]

    # -- iOS handoff: Safari tab -> Home Screen app (step 6 above) --
    def handoff_start(self, sid, ip):
        """A signed-in screen asks for a handoff: {"n": nonce, "ttl"}, or None (not a plain screen). A screen has one
        live handoff; a new one ends the old. The nonce is all the page learns: it derives h from its own key."""
        self._expire()
        s = self.screens.get(sid) if isinstance(sid, str) else None
        if not s or self.kind(s) != "screen":
            return None
        for n in [n for n, h in self.handoffs.items() if h["sid"] == sid]:
            del self.handoffs[n]
        nonce = secrets.token_hex(16)
        self.handoffs[nonce] = {"sid": sid, "ip": ip, "expires": self.clock() + HANDOFF_TTL}
        return {"n": nonce, "ttl": HANDOFF_TTL}

    def handoff_end(self, sid):
        """The page stopped its handoff (it ran out, or the tab went away): the nonce dies now."""
        for n in [n for n, h in self.handoffs.items() if h["sid"] == sid]:
            del self.handoffs[n]

    def submit_resume(self, nonce, sid, cn, mac, ip):
        """The Home Screen app opened with #h=&n=&s= and no key: it sends the handoff's nonce (n), its own fresh nonce
        (cn) and HMAC(h, "resume|" + n + "|" + cn), never h. Returns (status, body).
        Every refusal (expired, used, another address, wrong proof) is the same generic 403, so the answer says
        nothing about which check failed; it counts against the address only (code_ip), never the shared "*" lockout
        or a code's fail count. A wrong proof does not burn the handoff: h can't be guessed from the outside.
        Success: a NEW screen "<name> (Home Screen)" with the Safari screen's permissions, its key wrapped with h; the
        Safari screen is revoked at the new one's first sign-in (complete_handoff). Rights move, so no Approve click."""
        self._expire()
        wait = self.code_ip.blocked(ip)
        if wait:
            return 429, {"error": "Too many wrong tries. Try again in %d s." % wait, "retry": wait}
        rec = self.handoffs.get(nonce) if isinstance(nonce, str) and NONCE.fullmatch(nonce) else None
        parent = self.screens.get(rec["sid"]) if rec else None
        ok = parent is not None and rec["sid"] == sid and rec["ip"] == ip and isinstance(cn, str) and             NONCE.fullmatch(cn) is not None and isinstance(mac, str) and len(mac) == 64 and             hmac.compare_digest(mac.lower().encode(), hmac_hex(self.handoff_key(parent, nonce), "resume|%s|%s" % (nonce, cn)).encode())
        if not ok:
            self.code_ip.fail(ip)
            return 403, {"error": "expired", "message": "Link expired, enter the code."}
        refused = self._full()                              # before the handoff is used
        if refused:
            return refused
        del self.handoffs[nonce]                            # single use
        h = self.handoff_key(parent, nonce)
        name = clean_name(parent["name"]) if parent["name"].endswith(HANDOFF_SUFFIX) else             clean_name(parent["name"][:NAME_MAX - len(HANDOFF_SUFFIX)] + HANDOFF_SUFFIX)
        for old in self.pending_children(parent["id"]):     # one pending child per parent: the newest wins
            self.revoke(old["id"])
        key, s = self.add_screen(name, list(parent["perms"]), ip)
        self.screens[s["id"]]["handoff_parent"] = parent["id"]
        self.save()
        self.code_ip.ok(ip)
        self.joined = self.joined[-19:] + [{"id": s["id"], "name": s["name"], "ip": ip, "at": int(self.clock()),
                                            "offer": None}]
        return 200, {"status": "approved", "wrapped": wrap(key, h, cn), "screen": s, "device": self.device}

    def handoff_key(self, s, nonce):
        """h: derived from the screen's key, never sent. The page has the same function in JavaScript."""
        return hmac_hex(self.key_of(s), "handoff|" + nonce)

    def complete_handoff(self, sid):
        """The Home Screen screen signed in for the first time: its Safari parent is revoked. Returns the parent's id,
        or None (not a handoff screen, or the parent is gone already)."""
        s = self.screens.get(sid)
        parent = s.pop("handoff_parent", None) if s else None
        if not parent:
            return None
        self.save()
        if parent not in self.screens:
            return None
        # what the parent kept on its own record moves to the child first: revoking deletes the record, and with it
        # the Home layout (and the revision, so an editor holding an older number stays stale), the form and sizes
        # it reported, and any permissions changed on the PC since the handoff began. The child keeps its own name.
        p = self.screens[parent]
        for k in ("layout", "layout_rev"):
            s.pop(k, None)
            if k in p:
                s[k] = copy.deepcopy(p[k])
        if p.get("form") and not s.get("form"):
            s["form"], s["bento"] = p["form"], copy.deepcopy(p.get("bento") or {})
        s["perms"] = list(p["perms"])
        self.revoke(parent)                                 # saves
        return parent

    @staticmethod
    def _kind_perms(kind, perms):
        if kind == "mcp" and not set(perms) <= set(MCP_PERMS):
            raise ValueError("an AI client (MCP) may only have %s" % " and ".join(MCP_PERMS))
        return perms

    def add_screen(self, name, perms=None, ip=None, kind="screen"):
        """A new paired screen; returns (key, screen). Only the PC calls this (an approval, setup's own browser, or
        `statspad mcp pair` for kind "mcp")."""
        if kind not in KINDS:
            raise ValueError("kind must be one of %s" % ", ".join(KINDS))
        if len(self.screens) >= MAX_SCREENS:
            raise ValueError("too many paired screens; revoke one first")
        perms = self._kind_perms(kind, clean_perms(list(perms) if perms is not None else list(DEFAULT_PERMS)))
        sid = "s" + secrets.token_hex(8)
        self.screens[sid] = {"id": sid, "name": clean_name(name), "salt": secrets.token_hex(16), "perms": perms,
                             "created": int(self.clock()), "last_seen": None, "last_ip": ip, "kind": kind}
        self.save()
        return self.key_of(self.screens[sid]), self.public(self.screens[sid])

    def set_device_name(self, name):
        self.device["name"] = clean_name(name, "PC")
        self.save()

    def collect(self, rid, mac=None):
        """The screen asks how its request went. The key is handed out once. A request made by link must prove the
        token (mac = HMAC(token, "wait|" + rid)) and gets its key wrapped, as on the one-tap path: someone who saw the
        request id on the Wi-Fi can neither collect nor read the key."""
        self._expire()
        q = self.requests.get(rid) if isinstance(rid, str) else None
        if not q:
            return {"status": "expired"}
        lk = q.get("link")
        if lk and not (isinstance(mac, str) and len(mac) == 64 and
                       hmac.compare_digest(mac.lower().encode(), hmac_hex(lk["token"], "wait|" + rid).encode())):
            return {"status": "expired"}                    # nothing about the request, and it stays for the screen
        if q["status"] == "approved":
            del self.requests[rid]
            s = self.screens.get(q["screen"])
            if not s:
                return {"status": "denied"}
            out = {"status": "approved", "screen": self.public(s), "device": self.device}
            if lk:
                out["wrapped"] = wrap(q["key"], lk["token"], lk["nonce"])
            else:
                out["key"] = q["key"]
            return out
        if q["status"] == "denied":
            del self.requests[rid]
        return {"status": q["status"]}

    # -- screens --
    def authenticate(self, sid, nonce, mac, ip):
        """The screen whose key signed this connection's nonce, or None. Wrong answers count against the address."""
        if self.key_ip.blocked(ip):
            return None
        s = self.screens.get(sid) if isinstance(sid, str) else None
        good = s is not None and isinstance(mac, str) and len(mac) == 64 and \
            hmac.compare_digest(mac.lower().encode(), hmac_hex(self.key_of(s), "auth|" + nonce).encode())
        if not good:
            self.key_ip.fail(ip)
            return None
        self.key_ip.ok(ip)
        return s

    def allowed(self, sid, perm):
        s = self.screens.get(sid)
        return bool(s) and perm in s["perms"]

    def touch(self, sid, ip):
        s = self.screens.get(sid)
        if not s:
            return
        now = int(self.clock())
        s["last_seen"], s["last_ip"] = now, ip
        if now - self._seen_saved.get(sid, 0) >= 60:
            self._seen_saved[sid] = now
            self.save()

    @staticmethod
    def public(s):
        return dict({k: s[k] for k in ("id", "name", "perms", "created", "last_seen", "last_ip")},
                    kind=s.get("kind", "screen"))

    @staticmethod
    def kind(s):
        return s.get("kind", "screen") if s else None

    def list(self):
        return [self.public(s) for s in sorted(self.screens.values(), key=lambda s: s["created"])]

    def _get(self, sid):
        s = self.screens.get(sid)
        if not s:
            raise KeyError("no such screen")
        return s

    def rename(self, sid, name):
        self._get(sid)["name"] = clean_name(name)
        self.save()

    def set_perms(self, sid, perms):
        s = self._get(sid)
        s["perms"] = self._kind_perms(self.kind(s), clean_perms(perms))
        for c in self.pending_children(sid):                 # a Home Screen child not yet signed in follows its parent
            c["perms"] = list(s["perms"])
        self.save()

    def pending_children(self, sid):
        """Home Screen screens made from this one (handoff) that have not signed in yet."""
        return [c for c in self.screens.values() if c.get("handoff_parent") == sid]

    def set_layout(self, sid, layout):
        """A screen's own Home ({"v", "rev", "land", "port"}, already checked by layout.py), or None: it follows the
        default again. A reset moves the revision on and keeps it on the record: an editor still holding the
        number from before the reset is then stale, and can't bring the old layout back."""
        s = self._get(sid)
        if layout is None:
            old = s.pop("layout", None)
            last = old.get("rev") if isinstance(old, dict) else s.get("layout_rev")
            last = last if isinstance(last, int) and not isinstance(last, bool) and last >= 0 else 0
            s["layout_rev"] = min(last + 1, 2 ** 32)
        else:
            s["layout"] = layout
            s.pop("layout_rev", None)
        self.save()

    def set_form(self, sid, form, orient, size):
        """What a screen reports about itself: "tablet" or "phone", and its Home area in CSS pixels ([w, h]) while it
        is turned that way ("land" or "port"). Saved only when it changed (a screen reports on every connect and
        turn)."""
        s = self._get(sid)
        bento = dict(s.get("bento") or {}) if isinstance(s.get("bento"), dict) else {}
        if s.get("form") != form:
            bento = {}                                        # sizes from another form don't apply any more
        bento[orient] = size
        if s.get("form") != form or s.get("bento") != bento:
            s["form"], s["bento"] = form, bento
            self.save()

    def revoke(self, sid):
        self._get(sid)
        gone = [sid] + [c["id"] for c in self.pending_children(sid)]   # a pending handoff child never outlives its parent
        for g in gone:
            del self.screens[g]
        self.save()
        for g in gone:
            for cb in list(self.on_revoke):
                cb(g)


def legacy_token(cfg, data_dir):
    """A v2-style shared token is never trusted again; this only reports that one is still around."""
    return bool(cfg.get("token")) or (Path(data_dir) / ".token").exists()
