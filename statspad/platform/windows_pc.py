# SPDX-License-Identifier: AGPL-3.0-or-later
"""Windows backends for pc.py's controls: master volume and outputs (pycaw, Core Audio over COM), open windows and
their icons (user32, dwmapi, gdi32 through ctypes), and the clipboard (user32, kernel32). pc.py holds the rules
around them (the security boundary) and stays platform-neutral; platform/windows.py hands these out."""
import ctypes
import io
import time
from concurrent.futures import ThreadPoolExecutor


class PycawAudio:
    """Real backend. COM objects live on one thread, so every call goes through a single worker."""

    def __init__(self):
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="audio", initializer=self._init)

    @staticmethod
    def _init():
        import comtypes
        comtypes.CoInitialize()

    def run(self, fn, *a):
        return self.pool.submit(fn, *a).result(timeout=5)

    @staticmethod
    def _ev():
        from pycaw.pycaw import AudioUtilities
        return AudioUtilities.GetSpeakers().EndpointVolume

    def get(self):
        def f():
            ev = self._ev()
            return {"volume": int(round(ev.GetMasterVolumeLevelScalar() * 100)), "muted": bool(ev.GetMute())}
        return self.run(f)

    def set_volume(self, v):
        def f():
            ev = self._ev()
            ev.SetMasterVolumeLevelScalar(v / 100.0, None)
            if v > 0 and ev.GetMute():
                ev.SetMute(0, None)
        return self.run(f)

    def set_mute(self, on):
        return self.run(lambda: self._ev().SetMute(1 if on else 0, None))

    def outputs(self):
        def f():
            from pycaw.constants import DEVICE_STATE, EDataFlow
            from pycaw.pycaw import AudioUtilities
            default = AudioUtilities.GetSpeakers().id
            out = []
            for d in AudioUtilities.GetAllDevices(data_flow=EDataFlow.eRender.value,
                                                  device_state=DEVICE_STATE.ACTIVE.value):
                if d.id and d.FriendlyName:
                    out.append({"id": d.id, "name": d.FriendlyName, "default": d.id == default})
            return out
        return self.run(f)

    def set_default(self, dev_id):
        def f():
            from pycaw.constants import ERole
            from pycaw.pycaw import AudioUtilities
            AudioUtilities.SetDefaultDevice(dev_id, roles=[ERole.eConsole, ERole.eMultimedia, ERole.eCommunications])
        return self.run(f)

    def close(self):
        self.pool.shutdown(wait=False)


class Win32Windows:
    """Top-level app windows: visible, titled, not cloaked (other desktops, suspended UWP), no owner."""

    def __init__(self):
        from ctypes import wintypes
        self.w = wintypes
        u = self.u = ctypes.windll.user32
        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindow.argtypes = [wintypes.HWND]
        u.IsIconic.argtypes = [wintypes.HWND]
        u.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
        u.GetWindow.restype = wintypes.HWND
        u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetForegroundWindow.restype = wintypes.HWND
        u.SendMessageTimeoutW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM,
                                          ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_size_t)]
        u.GetClassLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetClassLongPtrW.restype = ctypes.c_size_t
        u.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, wintypes.DWORD, ctypes.c_size_t]
        self.dwm = ctypes.windll.dwmapi
        self.dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

    def _cloaked(self, h):
        v = ctypes.c_int(0)
        return self.dwm.DwmGetWindowAttribute(h, 14, ctypes.byref(v), 4) == 0 and v.value != 0

    def list(self):
        import psutil
        u, out = self.u, []
        fg = u.GetForegroundWindow()
        proto = ctypes.WINFUNCTYPE(ctypes.c_bool, self.w.HWND, self.w.LPARAM)

        def cb(h, _):
            if not u.IsWindowVisible(h) or u.GetWindow(h, 4) or self._cloaked(h):  # GW_OWNER
                return True
            if u.GetWindowLongW(h, -20) & 0x80:  # WS_EX_TOOLWINDOW
                return True
            n = u.GetWindowTextLengthW(h)
            if not n:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(h, buf, n + 1)
            pid = self.w.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            try:
                exe = psutil.Process(pid.value).name()
            except Exception:
                exe = ""
            if exe.lower() in ("textinputhost.exe", "shellexperiencehost.exe", "searchhost.exe",
                               "startmenuexperiencehost.exe", "lockapp.exe"):
                return True
            out.append({"id": int(h), "title": buf.value[:120], "app": exe.rsplit(".", 1)[0][:40],
                        "exe": exe.lower(), "active": h == fg, "min": bool(u.IsIconic(h))})
            return True
        u.EnumWindows(proto(cb), 0)
        return out

    def focus(self, h):
        u = self.u
        if u.IsIconic(h):
            u.ShowWindow(h, 9)  # SW_RESTORE
        # Windows only lets the process that last had input change the foreground; a tapped Alt counts.
        u.keybd_event(0x12, 0, 0, 0)
        u.keybd_event(0x12, 0, 2, 0)
        return bool(u.SetForegroundWindow(h))

    def icon_png(self, h, size=32):
        """The window's own icon as a PNG (alpha from drawing on black and on white), or None."""
        from PIL import Image
        u, g = self.u, ctypes.windll.gdi32
        res = ctypes.c_size_t(0)
        hicon = 0
        for which in (1, 2, 0):  # ICON_BIG, ICON_SMALL2, ICON_SMALL
            if u.SendMessageTimeoutW(h, 0x7F, which, 0, 2, 150, ctypes.byref(res)) and res.value:
                hicon = res.value
                break
        if not hicon:
            hicon = u.GetClassLongPtrW(h, -14) or u.GetClassLongPtrW(h, -34)  # GCLP_HICON, GCLP_HICONSM
        if not hicon:
            return None
        vp = ctypes.c_void_p
        for fn, args in ((u.GetDC, [vp]), (g.CreateCompatibleDC, [vp]), (g.CreateCompatibleBitmap, [vp, ctypes.c_int, ctypes.c_int]),
                         (g.SelectObject, [vp, vp]), (g.CreateSolidBrush, [ctypes.c_uint32])):
            fn.argtypes, fn.restype = args, vp
        g.DeleteObject.argtypes = [vp]
        g.DeleteDC.argtypes = [vp]
        u.ReleaseDC.argtypes = [vp, vp]
        u.FillRect.argtypes = [vp, vp, vp]
        g.GetDIBits.argtypes = [vp, vp, ctypes.c_uint, ctypes.c_uint, vp, vp, ctypes.c_uint]
        hdc = u.GetDC(None)
        mdc = g.CreateCompatibleDC(hdc)
        bmp = g.CreateCompatibleBitmap(hdc, size, size)
        old = g.SelectObject(mdc, bmp)
        planes = []
        try:
            u.DrawIconEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_size_t, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
            for bg in (0x000000, 0xFFFFFF):
                brush = g.CreateSolidBrush(bg)
                rect = (ctypes.c_long * 4)(0, 0, size, size)
                u.FillRect(mdc, ctypes.byref(rect), brush)
                g.DeleteObject(brush)
                u.DrawIconEx(mdc, 0, 0, hicon, size, size, 0, None, 3)  # DI_NORMAL
                hdr = (ctypes.c_uint32 * 10)(40, size, ctypes.c_uint32(-size).value, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)
                buf = ctypes.create_string_buffer(size * size * 4)
                g.SelectObject(mdc, old)
                g.GetDIBits(mdc, bmp, 0, size, buf, ctypes.byref(hdr), 0)
                old = g.SelectObject(mdc, bmp)
                planes.append(buf.raw)
        finally:
            g.SelectObject(mdc, old)
            g.DeleteObject(bmp)
            g.DeleteDC(mdc)
            u.ReleaseDC(None, hdc)
        black, white = planes
        px = bytearray(size * size * 4)
        for i in range(0, len(px), 4):
            a = 255 - min(255, max(0, white[i + 1] - black[i + 1]))
            px[i + 3] = a
            if a:
                for c in range(3):  # un-premultiply the copy drawn on black
                    px[i + c] = min(255, black[i + 2 - c] * 255 // a)
        if not any(px[3::4]):
            return None
        out = io.BytesIO()
        Image.frombytes("RGBA", (size, size), bytes(px)).save(out, "PNG")
        return out.getvalue()


class Win32Clipboard:
    def __init__(self):
        from ctypes import wintypes
        u, k = ctypes.windll.user32, ctypes.windll.kernel32
        u.OpenClipboard.argtypes = [wintypes.HWND]
        u.GetClipboardData.restype = ctypes.c_void_p
        u.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        u.SetClipboardData.restype = ctypes.c_void_p
        u.GetClipboardSequenceNumber.restype = wintypes.DWORD
        u.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        u.RegisterClipboardFormatW.restype = ctypes.c_uint
        u.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
        k.GlobalLock.argtypes = [ctypes.c_void_p]
        k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalUnlock.argtypes = [ctypes.c_void_p]
        k.GlobalAlloc.restype = ctypes.c_void_p
        k.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        k.GlobalFree.argtypes = [ctypes.c_void_p]
        self.u, self.k = u, k

    def seq(self):
        return self.u.GetClipboardSequenceNumber()

    def _open(self):
        for _ in range(10):
            if self.u.OpenClipboard(None):
                return True
            time.sleep(0.03)
        return False

    def _private(self):
        """True for an item a password manager marked: ExcludeClipboardContentFromMonitorProcessing present, or
        CanIncludeInClipboardHistory = 0. Call with the clipboard open."""
        u = self.u
        if u.IsClipboardFormatAvailable(u.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")):
            return True
        fmt = u.RegisterClipboardFormatW("CanIncludeInClipboardHistory")
        if u.IsClipboardFormatAvailable(fmt):
            h = u.GetClipboardData(fmt)
            p = self.k.GlobalLock(h) if h else None
            if p:
                try:
                    return ctypes.c_uint32.from_address(p).value == 0
                finally:
                    self.k.GlobalUnlock(h)
        return False

    def get(self):
        if not self._open():
            return None
        try:
            if self._private():
                return ""
            h = self.u.GetClipboardData(13)  # CF_UNICODETEXT
            if not h:
                return ""
            p = self.k.GlobalLock(h)
            try:
                return ctypes.wstring_at(p) if p else ""
            finally:
                self.k.GlobalUnlock(h)
        finally:
            self.u.CloseClipboard()

    def set(self, text):
        data = ctypes.create_unicode_buffer(text)
        n = ctypes.sizeof(data)
        h = self.k.GlobalAlloc(0x0002, n)  # GMEM_MOVEABLE
        p = self.k.GlobalLock(h)
        ctypes.memmove(p, data, n)
        self.k.GlobalUnlock(h)
        if not self._open():
            self.k.GlobalFree(h)
            raise OSError("clipboard is busy")
        try:
            self.u.EmptyClipboard()
            if not self.u.SetClipboardData(13, h):
                self.k.GlobalFree(h)
                raise OSError("clipboard write failed")
        finally:
            self.u.CloseClipboard()
