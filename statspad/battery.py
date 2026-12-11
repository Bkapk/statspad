# SPDX-License-Identifier: AGPL-3.0-or-later
"""Battery of wireless devices, read straight from HID (hidapi). Read-only: nothing is ever written to a
device except the standard "what is your battery" questions below.

* Logitech (MX Master 4 and other HID++ 2.0 devices) through a Bolt/Unifying receiver or Bluetooth:
  feature UNIFIED_BATTERY (0x1004) -> exact percent and charging state.
* Sony DualSense / DualSense Edge over Bluetooth or USB: the battery byte of the input report
  (same parsing as the PS5 Controller Battery badge): 10 % bands and charging.

* The PC's own battery (a laptop), through psutil: "This PC", always the first row. A desktop has none and
  nothing changes there.

Devices that don't answer (off, asleep, out of range) are left out, so the iPad hides them.
STATSPAD_FAKE_PC=1 and the demo swap in a stand-in with a mouse and a controller (the demo adds a laptop).
"""
import sys
import threading
import time

import psutil

from . import paths

try:
    import hid
    AVAILABLE = True
except Exception:  # hidapi not installed
    hid = None
    AVAILABLE = False

LOGI = 0x046D
RECEIVERS = {0xC548: "Bolt", 0xC52B: "Unifying", 0xC547: "Bolt"}
SONY = 0x054C
DUALSENSE = {0x0CE6: "DualSense", 0x0DF2: "DualSense Edge"}
SWID = 0x0A


# ---------- parsing (pure, unit-tested) ----------
def parse_dualsense(report):
    """(percent, charging) from a DualSense input report, or None if it has no battery byte.
    Bluetooth extended report 0x31 -> byte 54, USB report 0x01 -> byte 53. Low nibble 0-10 is the level in
    10 % bands, high nibble 0 discharging, 1 charging, 2 full."""
    if not report:
        return None
    if report[0] == 0x31 and len(report) > 54:
        status = report[54]
    elif report[0] == 0x01 and len(report) > 53:
        status = report[53]
    else:
        return None
    level, state = min(status & 0x0F, 10), status >> 4
    if state == 0x2:
        return 100, False, True
    pct = min(100, level * 10 + 5) if level < 10 else 100   # middle of the 10 % band the controller reports
    return pct, state == 0x1, False


def parse_unified_battery(params):
    """HID++ 2.0 UNIFIED_BATTERY get_status reply: [percent, level flags, charging status, ...].
    Charging status: 0 discharging, 1 charging, 2 charging slowly, 3 full, 4 error."""
    if not params or len(params) < 3:
        return None
    pct, chg = params[0], params[2]
    if pct > 100:
        return None
    return int(pct), chg in (1, 2), chg == 3


def kind_of(name):
    n = name.lower()
    if "keys" in n or "keyboard" in n or "craft" in n:
        return "keyboard"
    if "dualsense" in n or "controller" in n:
        return "gamepad"
    return "mouse"


def hid_here():
    """Wireless devices are read on Windows (and wherever hidapi was used before); not on a Mac (there only the Mac's own battery, via pmset)."""
    return AVAILABLE and sys.platform != "darwin"


def pc_battery(sensor=None):
    """The PC's own battery as a device row, or None on a desktop (no battery) or if the OS won't say.
    `left` is whole minutes until empty while discharging, else None (charging, full or unknown).
    A Mac reads `pmset -g batt` (platform/macos.py) unless a sensor stand-in is given."""
    if sensor is None and sys.platform == "darwin":
        from .platform import macos
        return macos.pc_battery()
    try:
        sb = (sensor or psutil.sensors_battery)()
    except Exception:  # no sensor support on this OS, or the OS call failed
        return None
    if sb is None:
        return None
    raw = sb.percent
    # Windows says 255 for "unknown" and psutil passes it on: an unknown reading leaves the row out (as on a desktop),
    # it is never clamped into "100 %, full"
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0 <= raw <= 100:
        return None
    pct = int(round(raw))
    plugged = bool(sb.power_plugged)
    secs = sb.secsleft
    left = None
    if not plugged and isinstance(secs, (int, float)) and 0 < secs < 48 * 3600 \
            and secs not in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN):
        left = int(secs // 60)
    return {"id": "pc", "name": "This PC", "kind": "laptop", "pct": pct, "charging": plugged and pct < 100,
            "full": plugged and pct >= 100, "left": left, "source": "psutil"}


# ---------- Logitech HID++ ----------
class HidPP:
    def __init__(self, dev):
        self.dev = dev

    def req(self, idx, feat, fn, params=b"", wait=0.6):
        msg = bytes([0x11, idx, feat, (fn << 4) | SWID]) + bytes(params)
        self.dev.write(msg + bytes(20 - len(msg)))
        end = time.monotonic() + wait
        while time.monotonic() < end:
            r = self.dev.read(20, 100)
            if not r or len(r) < 4 or r[1] != idx:
                continue
            if r[2] == 0xFF and r[3] == feat:      # HID++ 2.0 error
                return None
            if r[0] == 0x10 and r[2] == 0x8F:      # HID++ 1.0 error (e.g. no device in that slot)
                return None
            if r[2] == feat and (r[3] & 0x0F) == SWID:
                return bytes(r[4:])
        return None

    def feature(self, idx, fid, wait=0.6):
        r = self.req(idx, 0, 0, bytes([fid >> 8, fid & 0xFF]), wait)
        return r[0] if r and r[0] else None

    def name(self, idx):
        f = self.feature(idx, 0x0005)
        if not f:
            return None
        r = self.req(idx, f, 0)
        n, out = (r[0] if r else 0), b""
        while len(out) < n:
            part = self.req(idx, f, 1, bytes([len(out)]))
            if not part:
                break
            out += part[:n - len(out)]
        return out.decode("utf-8", "replace").strip("\x00 ") or None


class Batteries:
    """Polled from a worker thread; `read()` returns a list of {id, name, kind, pct, charging, full, source}."""
    RESCAN = 300  # s between looking for newly paired Logitech devices

    def __init__(self, sensor=None):
        self.sensor = sensor    # psutil.sensors_battery stand-in (tests)
        self.logi = {}          # hid path -> {idx: (name, feature index)}
        self.scanned = 0.0
        self.lock = threading.Lock()
        self.last = {}          # id -> (device, polls missed): a sleeping mouse misses a poll now and then

    def _logi_paths(self):
        out = []
        for d in hid.enumerate(LOGI):
            if d["usage_page"] == 0xFF00 and d["usage"] == 2 and d["product_id"] in RECEIVERS:
                out.append((d["path"], range(1, 7)))
            elif d["usage_page"] == 0xFF43 and d["usage"] == 0x0202:   # Bluetooth-direct HID++ device
                out.append((d["path"], (0xFF,)))
        return out

    def _read_logi(self, now):
        res = []
        rescan = now - self.scanned > self.RESCAN
        paths = self._logi_paths()
        for path, slots in paths:
            known = self.logi.get(path)
            dev = hid.device()
            try:
                dev.open_path(path)
                pp = HidPP(dev)
                if not known or rescan:
                    known = {}
                    pp.req(0xFF, 0, 1, wait=1.0)   # receiver ping: absorbs the slow first reply after opening
                    for idx in slots:
                        f = pp.feature(idx, 0x1004, wait=0.8)
                        if f:
                            known[idx] = (pp.name(idx) or "Logitech device", f)
                    if known:                      # an empty scan (all asleep) is retried next poll, not cached
                        self.logi[path] = known
                for idx, (name, f) in known.items():
                    # the first request after opening the receiver can take ~0.7 s (device waking): wait, retry once
                    st = parse_unified_battery(pp.req(idx, f, 1, wait=1.5) or pp.req(idx, f, 1, wait=1.5))
                    if st:
                        pct, charging, full = st
                        res.append({"id": "logi-%d-%s" % (idx, name), "name": name, "kind": kind_of(name),
                                    "pct": pct, "charging": charging, "full": full, "source": "Logitech HID++"})
            except OSError:
                self.logi.pop(path, None)
            finally:
                dev.close()
        if rescan:
            self.scanned = now
        live = {p for p, _ in paths}
        for p in list(self.logi):
            if p not in live:
                del self.logi[p]
        return res

    def _read_sony(self):
        res = []
        for info in hid.enumerate(SONY):
            name = DUALSENSE.get(info["product_id"])
            if not name:
                continue
            dev = hid.device()
            try:
                dev.open_path(info["path"])
                dev.get_feature_report(0x05, 41)   # makes a Bluetooth controller send the full report with battery
                end = time.monotonic() + 1.5
                while time.monotonic() < end:
                    st = parse_dualsense(dev.read(100, 300))
                    if st:
                        pct, charging, full = st
                        res.append({"id": "ds-" + str(info.get("serial_number") or info["path"][-12:]), "name": name,
                                    "kind": "gamepad", "pct": pct, "charging": charging, "full": full,
                                    "source": "DualSense HID", "approx": True})
                        break
            except OSError:
                pass
            finally:
                dev.close()
        return res

    def read(self):
        pc = pc_battery(self.sensor)
        if not hid_here():
            return [pc] if pc else None
        with self.lock:
            now = time.monotonic()
            out = []
            for f in (lambda: self._read_logi(now), self._read_sony):
                try:
                    out += f()
                except Exception as e:  # one bad device never hides the others
                    print("battery:", str(e)[:120])
            return ([pc] if pc else []) + self.settle(out)     # This PC is always the first row

    def settle(self, out, grace=1):
        """Dedupe, and keep a device that missed up to `grace` polls in a row (asleep), then hide it."""
        fresh = {}
        for d in out:
            fresh.setdefault(d["id"], d)
        for k, (d, miss) in list(self.last.items()):
            if k not in fresh:
                if miss < grace:
                    self.last[k] = (d, miss + 1)
                else:
                    del self.last[k]
        for k, d in fresh.items():
            self.last[k] = (d, 0)
        return [d for d, _ in self.last.values()]


class FakeBatteries:
    def __init__(self, laptop=False):
        self.devices = [{"id": "pc", "name": "This PC", "kind": "laptop", "pct": 78, "charging": False,
                         "full": False, "left": 194, "source": "stand-in"}] if laptop else []
        self.devices += [
            {"id": "logi-2-MX Master 4", "name": "MX Master 4", "kind": "mouse", "pct": 64, "charging": False,
             "full": False, "source": "stand-in"},
            {"id": "ds-1", "name": "DualSense", "kind": "gamepad", "pct": 35, "charging": True, "full": False,
             "source": "stand-in", "approx": True},
        ]

    def read(self):
        return [dict(d) for d in self.devices]


def make(sensor=None):
    from . import platform
    if platform.in_demo():                                        # the demo never opens a real device
        return FakeBatteries(laptop=True)
    if paths.env("FAKE_PC") == "1":
        return FakeBatteries()
    return Batteries(sensor) if hid_here() or pc_battery(sensor) else None
