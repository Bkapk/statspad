# SPDX-License-Identifier: AGPL-3.0-or-later
"""TEST ONLY: the server for tools/android_app_check.js. As tools/link_pair_server.py (the "not from this PC" guard off,
because the check's browser is on this PC), plus album art and one spoken reply, so the check sees both load."""
import asyncio
import io
import sys

from PIL import Image

from statspad import access, server
from statspad.cli import main

access.link_from_pc = lambda req: False
real = server.make_app


def make_app(*a, **k):
    app = real(*a, **k)

    async def feed(app):
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), "#7d6bd6").save(buf, "JPEG")
        app["clips"]["t1"] = app["clips"]["silence"] * 1

        async def loop():
            while True:
                app["media"].art = ("k1", buf.getvalue())
                for m in ({"type": "media", "app": "Test", "title": "Song", "artist": "Band", "album": "", "status": "playing",
                           "pos": 1, "dur": 100, "art": "k1", "at": 0}, {"type": "say", "id": "t1", "text": "hi"}):
                    await server.broadcast(app, server.json.dumps(m, separators=(",", ":")))
                await asyncio.sleep(2)
        t = asyncio.create_task(loop())
        yield
        t.cancel()
    app.cleanup_ctx.append(feed)
    return app


server.make_app = make_app
sys.exit(main(["run"] + sys.argv[1:]))
