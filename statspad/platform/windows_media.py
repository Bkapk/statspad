# SPDX-License-Identifier: AGPL-3.0-or-later
"""Now Playing on Windows: the media session (GlobalSystemMediaTransportControls) through WinRT. Works with
Spotify, browsers and any app that shows in the Windows volume flyout. No API keys. media.py holds the neutral parts
(artwork resizing and colours, app names, the Controller thread); platform/windows.py hands this out."""
import hashlib
import time

from ..media import app_name, art_colours, resize_art

try:
    from winrt.windows.media.control import \
        GlobalSystemMediaTransportControlsSessionManager as Manager
    from winrt.windows.storage.streams import Buffer, InputStreamOptions
    AVAILABLE = True
except Exception:  # not Windows, or winrt packages missing
    AVAILABLE = False

STATUS = {0: "closed", 1: "opened", 2: "changing", 3: "stopped", 4: "playing", 5: "paused"}


def _secs(td):
    return td.total_seconds() if td is not None else 0.0


class Media:
    available = AVAILABLE        # platform adapters' media backends all say whether they can run

    def __init__(self):
        self.mgr = None
        self.art = None          # (key, jpeg bytes, colours)
        self.art_key = None

    async def _session(self):
        if not AVAILABLE:
            return None
        if self.mgr is None:
            self.mgr = await Manager.request_async()
        return self.mgr.get_current_session()

    async def read(self):
        """Snapshot of the current session, or {"app": None} when nothing is playing."""
        s = await self._session()
        if s is None:
            return {"type": "media", "app": None}
        props = await s.try_get_media_properties_async()
        tl, pb = s.get_timeline_properties(), s.get_playback_info()
        status = STATUS.get(int(pb.playback_status), "unknown")
        pos, end, start = _secs(tl.position), _secs(tl.end_time), _secs(tl.start_time)
        # position is only as fresh as last_updated_time; advance it while playing
        try:
            age = time.time() - tl.last_updated_time.timestamp()
        except Exception:
            age = 0
        if status == "playing" and 0 < age < 86400:
            pos += age
        dur = max(0.0, end - start)
        pos = min(max(0.0, pos - start), dur) if dur else 0.0
        key = hashlib.sha1(("%s|%s|%s" % (props.title, props.artist, props.album_title)).encode("utf-8")).hexdigest()[:12]
        if props.thumbnail is not None and key != self.art_key:
            self.art_key = key
            self.art = None
            try:
                jpg = await self._thumb(props.thumbnail)
                self.art = (key, jpg, art_colours(jpg)) if jpg else None
            except Exception:
                self.art = None
        ctl = pb.controls
        return {"type": "media", "app": app_name(s.source_app_user_model_id), "title": props.title or "",
                "artist": props.artist or props.album_artist or "", "album": props.album_title or "",
                "status": status, "pos": round(pos, 1), "dur": round(dur, 1),
                "can_seek": bool(ctl.is_playback_position_enabled) and dur > 0,
                "can_next": bool(ctl.is_next_enabled), "can_prev": bool(ctl.is_previous_enabled),
                "art": key if self.art and self.art[0] == key else None,
                "art_color": self.art[2] if self.art and self.art[0] == key else None, "at": time.time()}

    async def _thumb(self, ref):
        stream = await ref.open_read_async()
        size = int(stream.size)
        if not size or size > 8 * 1024 * 1024:
            return None
        buf = Buffer(size)
        await stream.read_async(buf, size, InputStreamOptions.READ_AHEAD)
        return resize_art(bytes(buf))

    async def command(self, op, pos=None):
        """Fixed set of controls on the current session. op: play_pause, next, prev, seek."""
        s = await self._session()
        if s is None:
            return False
        if op == "play_pause":
            return bool(await s.try_toggle_play_pause_async())
        if op == "play":
            return bool(await s.try_play_async())
        if op == "pause":
            return bool(await s.try_pause_async())
        if op == "next":
            return bool(await s.try_skip_next_async())
        if op == "prev":
            return bool(await s.try_skip_previous_async())
        if op == "seek" and isinstance(pos, (int, float)) and pos >= 0:
            start = _secs(s.get_timeline_properties().start_time)
            ticks = int((start + float(pos)) * 10_000_000)  # 100 ns units
            return bool(await s.try_change_playback_position_async(ticks))
        return False
