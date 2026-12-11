# SPDX-License-Identifier: AGPL-3.0-or-later
"""Today's to-do list, stored on the PC in todo.json. Unfinished items carry over to the next day."""
import datetime as dt
import json
import secrets
from pathlib import Path

from .paths import write_atomic

MAX_ITEMS, MAX_TEXT = 40, 140
# Who added an item (its "by"): the owner screen (the one that ran setup), the PC itself (Statsy's [[todo:]]), any
# other paired screen, or an AI client (MCP). Only "owner" and "pc" items go into Statsy's prompt (trusted()): text
# from another screen or an AI client is never read to the model as if the owner wrote it. Items saved before the
# tag existed have none and count as untrusted.
BY = ("owner", "pc", "screen", "mcp")
TRUSTED_BY = ("owner", "pc")


def trusted(item):
    return isinstance(item, dict) and item.get("by") in TRUSTED_BY


class Todo:
    def __init__(self, path, today=None):
        self.path = Path(path)
        self._today = today or (lambda: dt.date.today().isoformat())
        self.data = {"date": self._today(), "items": [], "done_yesterday": 0}
        if self.path.exists():
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(d, dict) and isinstance(d.get("items"), list):
                    d["items"] = [i for i in d["items"] if isinstance(i, dict)]
                    self.data = d
            except (ValueError, OSError):
                pass
        self.roll()

    def roll(self):
        """New day: drop finished items, keep the rest (marked carried). Returns True if it changed."""
        today = self._today()
        if self.data.get("date") == today:
            return False
        items = self.data["items"]
        self.data = {"date": today, "done_yesterday": sum(1 for i in items if i.get("done")),
                     "items": [dict(i, carried=True) for i in items if not i.get("done")]}
        self.save()
        return True

    def save(self):
        write_atomic(self.path, json.dumps(self.data, ensure_ascii=False, indent=1))

    def view(self):
        items = self.data["items"]
        return {"type": "todo", "date": self.data["date"], "items": items,
                "done": sum(1 for i in items if i.get("done")), "total": len(items)}

    def _find(self, iid):
        for n, i in enumerate(self.data["items"]):
            if i.get("id") == iid:
                return n
        return -1

    def apply(self, msg, by):
        """op: add(text) · toggle(id) · delete(id) · move(id, to). by: who sends it (BY), set by the server from the
        sender's session, never from the message. Returns (ok, error)."""
        if by not in BY:
            raise ValueError("unknown sender %r" % (by,))
        self.roll()
        op, items = msg.get("op"), self.data["items"]
        if op == "add":
            text = msg.get("text")
            if not isinstance(text, str) or not text.strip():
                return False, "empty"
            if len(items) >= MAX_ITEMS:
                return False, "list full"
            items.append({"id": secrets.token_hex(4), "text": " ".join(text.split())[:MAX_TEXT], "done": False,
                          "by": by})
        elif op in ("toggle", "delete", "move"):
            n = self._find(msg.get("id"))
            if n < 0:
                return False, "not found"
            if op == "toggle":
                items[n]["done"] = not items[n].get("done")
            elif op == "delete":
                items.pop(n)
            else:
                to = msg.get("to")
                if not isinstance(to, int) or isinstance(to, bool):
                    return False, "bad index"
                it = items.pop(n)
                items.insert(max(0, min(to, len(items))), it)
        else:
            return False, "bad op"
        self.save()
        return True, None
