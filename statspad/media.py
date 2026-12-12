# SPDX-License-Identifier: AGPL-3.0-or-later
"""Now Playing, the platform-neutral parts: artwork resizing and colours, app names, and the Controller that runs
the media backend on its own thread. The backend itself comes from this OS's adapter (statspad/platform/: the
Windows media session through WinRT, Spotify and Music through AppleScript on macOS, NoMedia elsewhere)."""
import asyncio
import io
import threading
import time

APP_NAMES = {"spotify": "Spotify", "chrome": "Chrome", "msedge": "Edge", "firefox": "Firefox",
             "zunemusic": "Media Player", "vlc": "VLC", "applemusic": "Apple Music", "foobar2000": "foobar2000"}


def app_name(aumid):
    low = (aumid or "").lower()
    for k, v in APP_NAMES.items():
        if k in low:
            return v
    name = (aumid or "").split("!")[-1].split("\\")[-1]
    return name[:-4] if name.lower().endswith(".exe") else name or "Media"


def resize_art(raw, size=360, quality=78):
    """Square-ish small JPEG for the iPad (keeps aspect, fits in size x size)."""
    from PIL import Image
    im = Image.open(io.BytesIO(raw))
    im = im.convert("RGB")
    w, h = im.size
    # Spotify/YouTube thumbs often have letterbox bars; crop to the centre square when it is wide
    if w > h * 1.2:
        im = im.crop(((w - h) // 2, 0, (w - h) // 2 + h, h))
    im.thumbnail((size, size), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=quality, optimize=True)
    return out.getvalue()


# ---------- artwork colour: dominant colour, then made readable on the tile ----------
TILE_BG = {"dark": (17, 20, 26), "light": (255, 255, 255)}   # #11141a and #fff, the Home tile backgrounds
MIN_CONTRAST = 4.5


def _lin(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(rgb):
    r, g, b = rgb
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast(a, b):
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def readable(rgb, bg, minimum=MIN_CONTRAST):
    """Same hue and saturation, lightness moved (lighter on dark, darker on light) until contrast >= minimum."""
    import colorsys
    h, l, s = colorsys.rgb_to_hls(*[c / 255.0 for c in rgb])
    up = luminance(bg) < 0.5
    for _ in range(101):
        out = tuple(int(round(c * 255)) for c in colorsys.hls_to_rgb(h, l, s))
        if contrast(out, bg) >= minimum:
            return out
        l = min(1.0, l + 0.01) if up else max(0.0, l - 0.01)
    return (255, 255, 255) if up else (0, 0, 0)


def dominant(jpeg):
    """The artwork's most present colour, preferring a vivid one over greys when it covers a fair share."""
    import colorsys
    from PIL import Image
    im = Image.open(io.BytesIO(jpeg)).convert("RGB")
    im.thumbnail((48, 48))
    q = im.quantize(colors=8, method=Image.MEDIANCUT)
    pal = q.getpalette()
    counts = sorted(q.getcolors(), reverse=True)
    total = float(sum(c for c, _ in counts)) or 1.0
    best, score = None, -1.0
    for n, idx in counts:
        rgb = tuple(pal[idx * 3: idx * 3 + 3])
        _, l, s = colorsys.rgb_to_hls(*[c / 255.0 for c in rgb])
        vivid = s * (1 - abs(2 * l - 1))          # chroma: 0 for black, white and greys
        sc = (n / total) * (0.15 + vivid)
        if sc > score:
            best, score = rgb, sc
    return best


def hexc(rgb):
    return "#%02x%02x%02x" % rgb


def art_colours(jpeg):
    """{"dark": "#rrggbb", "light": "#rrggbb"}: the dominant colour, readable on each tile background."""
    base = dominant(jpeg)
    return {k: hexc(readable(base, bg)) for k, bg in TILE_BG.items()}


class NoMedia:
    """No media backend on this OS: `available` is False, so the media task never starts."""
    available = False

    async def read(self):
        return {"type": "media", "app": None}

    async def command(self, op, pos=None):
        return False


class Controller:
    """Runs every media call on its own thread and event loop, so a slow media session never
    stalls the deck's server loop (that was the play/pause lag).

    Presses are coalesced instead of queued:
    - play/pause becomes a target state ("play" or "pause"); only the latest target is applied.
    - next/prev repeated within 250 ms count once (a double tap or a bounce).
    - seek is latest-wins: while one seek runs, only the newest position waits.
    Each call has a 3 s limit. The server loop awaits results with asyncio.wrap_future.
    """
    DEBOUNCE = 0.25
    TIMEOUT = 3.0

    def __init__(self, media):
        self.media = media
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, name="statspad-media", daemon=True)
        self.thread.start()
        self._last = {}          # op -> monotonic time of last accepted press
        self._pending = {}       # "toggle"/"seek" -> latest wanted value
        self._running = set()
        self._lock = threading.Lock()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()
        self.loop.close()                # close(): the thread ends here (Media turned off, or the server stops)

    def _submit(self, coro):
        return asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, self.loop))

    async def read(self):
        return await self._submit(asyncio.wait_for(self.media.read(), self.TIMEOUT))

    def accept(self, op, now=None):
        """Debounce for next/prev. Returns False when this press repeats the last one too soon."""
        now = time.monotonic() if now is None else now
        last = self._last.get(op)
        if op in ("next", "prev") and last is not None and now - last < self.DEBOUNCE:
            return False
        self._last[op] = now
        return True

    async def _apply(self, slot, make_op):
        """Runs the newest wanted value for a slot; extra presses while it runs only update the value."""
        with self._lock:
            if slot in self._running:
                return "coalesced"
            self._running.add(slot)
        ok = False
        try:
            while True:
                with self._lock:
                    if slot not in self._pending:
                        self._running.discard(slot)
                        return ok
                    value = self._pending.pop(slot)
                op, pos = make_op(value)
                ok = await self._submit(asyncio.wait_for(self.media.command(op, pos), self.TIMEOUT))
        except BaseException:
            with self._lock:
                self._running.discard(slot)
                self._pending.pop(slot, None)
            raise

    async def command(self, op, pos=None, status=None):
        """op: play_pause (optionally with the status the iPad saw), play, pause, next, prev, seek.
        Returns True/False, "coalesced" (merged into a running call) or "debounced" (ignored)."""
        if op in ("play_pause", "play", "pause"):
            if op == "play_pause":
                target = "pause" if status == "playing" else "play" if status in ("paused", "stopped") else "toggle"
            else:
                target = op
            with self._lock:
                self._pending["play"] = target
            return await self._apply("play", lambda v: ("play_pause" if v == "toggle" else v, None))
        if op == "seek":
            with self._lock:
                self._pending["seek"] = pos
            return await self._apply("seek", lambda v: ("seek", v))
        if op in ("next", "prev"):
            if not self.accept(op):
                return "debounced"
            return await self._submit(asyncio.wait_for(self.media.command(op), self.TIMEOUT))
        return False

    STOP_WAIT = 2.0

    def close(self):
        """Media went off or the server stops. On the media thread: every call still pending there is cancelled and
        awaited, so its cleanup (finally) runs; then the loop stops and the thread ends. Returns at once."""
        try:
            self.loop.call_soon_threadsafe(self._start_stop)
        except RuntimeError:             # already closed
            pass

    def _start_stop(self):
        self.loop.create_task(self._stop())

    async def _stop(self):
        me = asyncio.current_task()
        pending = [t for t in asyncio.all_tasks(self.loop) if t is not me]
        for t in pending:
            t.cancel()
        try:
            if pending:
                await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), self.STOP_WAIT)
        except asyncio.TimeoutError:     # a call that ignores cancelling: stop anyway (its thread work is abandoned)
            pass
        finally:
            self.loop.stop()
