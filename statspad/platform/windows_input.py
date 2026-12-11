# SPDX-License-Identifier: AGPL-3.0-or-later
"""Windows input for the Remote trackpad: SendInput with relative mouse moves, clicks, wheel and Unicode text.
remote.py holds the rules (on/off, limits, bounds) and stays platform-neutral; platform/windows.py hands this out."""
import ctypes


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_ulong), ("wParamL", ctypes.c_ushort), ("wParamH", ctypes.c_ushort)]


class _U(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _U)]


MOVE, LDOWN, LUP, RDOWN, RUP, WHEEL, HWHEEL = 0x1, 0x2, 0x4, 0x8, 0x10, 0x800, 0x1000
KEY_UNICODE, KEY_UP = 0x4, 0x2


class Win32Input:
    def _send(self, items):
        arr = (_INPUT * len(items))(*items)
        if ctypes.windll.user32.SendInput(len(items), arr, ctypes.sizeof(_INPUT)) != len(items):
            raise OSError("Windows refused the input (the PC may be locked)")

    @staticmethod
    def _mouse(flags, dx=0, dy=0, data=0):
        i = _INPUT(type=0)
        i.u.mi = _MOUSEINPUT(dx, dy, ctypes.c_ulong(data & 0xFFFFFFFF).value, flags, 0, 0)
        return i

    def move(self, dx, dy):
        self._send([self._mouse(MOVE, dx, dy)])

    def click(self, button, n):
        down, up = (LDOWN, LUP) if button == "left" else (RDOWN, RUP)
        self._send([self._mouse(f) for _ in range(n) for f in (down, up)])

    def scroll(self, dy, dx):
        items = []
        if dy:
            items.append(self._mouse(WHEEL, data=dy))
        if dx:
            items.append(self._mouse(HWHEEL, data=dx))
        self._send(items)

    def type(self, text):
        items = []
        for unit in [text.encode("utf-16-le")[i:i + 2] for i in range(0, len(text.encode("utf-16-le")), 2)]:
            code = int.from_bytes(unit, "little")
            for fl in (KEY_UNICODE, KEY_UNICODE | KEY_UP):
                k = _INPUT(type=1)
                k.u.ki = _KEYBDINPUT(0, code, fl, 0, 0)
                items.append(k)
        self._send(items)
