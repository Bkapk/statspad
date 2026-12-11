# AI clients (MCP)

Statspad can give an AI app on the same PC (Claude Desktop, Claude Code, Cursor or any other MCP client) a few
read-and-press tools: the PC's stats, what it plays, the to-do list and your macro buttons. It is off by default.

- **stdio only.** The AI app starts `statspad mcp` itself and talks to it on stdin/stdout. Statspad opens no extra
  port for it: `statspad mcp` signs in to the Statspad already running on this PC, like a screen. It connects over
  loopback (`127.0.0.1`), or to the address in `config.json`'s `host` when that names one specific address instead
  of all of them.
- **Its own key.** The AI client is a paired screen of kind "mcp" with its own key and permissions. The key stays with
  the PC's own keys: in the keychain on Windows and Linux (or the data folder's private file when the keychain is
  off), and on a Mac in that private file, readable only by you; no client
  config file holds it. Revoke it like any screen and it stops working at once. The key signs in only from this PC
  (loopback, or the one address Statspad is bound to): copied to another machine it gets nothing.
- **It checks it reached your Statspad.** Before it signs in, the PC must prove it paired this key (the same proof
  a screen asks for, for the address and port the client dialled). Another program on that port gets no sign-in
  and none of its answers are used.
- **The same gates as a screen.** Every tool maps to a screen permission and a module, and the PC checks both for
  every call. A module that is off has no tools. While *AI clients (MCP)* is off, the client can't sign in, an open
  one is refused and closed, and its tool list is empty.

## Turn it on

1. Start Statspad (`statspad start`, or `uv run statspad`).
2. Turn on **AI clients (MCP)** in setup (`statspad setup`).
3. Pair the AI client once:

       statspad mcp pair            # view only: stats, now playing, to-dos
       statspad mcp pair macros     # also list and press your macro buttons

   Pairing again makes a new identity and revokes the old one. `statspad screens` lists it,
   `statspad revoke <id>` removes it.
4. Add Statspad to your AI app (below) and restart the app.

## Tools

| Tool | What it does | Permission | Module |
|---|---|---|---|
| `get_stats` | CPU, memory, GPU, network and disks right now | view | System |
| `get_now_playing` | App, title, artist, album, playing or paused | view | Media |
| `list_todos` | Today's to-do list | view | To-dos |
| `add_todo` | Adds one item (`text`, up to 140 characters) | view | To-dos |
| `list_macros` | The macro buttons this PC offers (id, label, group) | macros | Macros |
| `press_macro` | Presses one of them by `id` | macros | Macros |

There is no tool that runs commands, reads files or changes settings. `press_macro` only presses buttons the PC
set up; the PC looks the id up in its own allowlist, as it does for the dashboard.

The tools carry MCP annotations: the four reads are `readOnlyHint`, `press_macro` is `destructiveHint` (a macro does
whatever you set it up to do), so an AI app can ask you before it presses one. Text someone else may have written
(media titles from any app or website, to-do items) comes back as `{"untrusted_text": "..."}` with a note: the AI app
should treat it as data, not instructions.

Every to-do records who added it: the owner screen (the one that ran setup), the PC itself (Statsy), another screen or
an AI client. Statsy's prompt only includes the owner's and the PC's own, so a to-do added through `add_todo` shows
on the screens but is never read to Statsy's model.

## Client config

Replace `C:\path\to\statspad` with the folder you cloned. If you run Statspad with a custom data folder or config,
add `"env": {"STATSPAD_DATA": "...", "STATSPAD_CONFIG": "..."}` to the server entry so `statspad mcp` finds the same
PC and key.

**Claude Desktop** (`claude_desktop_config.json`, Settings → Developer → Edit Config):

```json
{
  "mcpServers": {
    "statspad": {
      "command": "uv",
      "args": ["run", "--directory", "C:\\path\\to\\statspad", "statspad", "mcp"]
    }
  }
}
```

**Claude Code**:

```
claude mcp add statspad -- uv run --directory "C:\path\to\statspad" statspad mcp
```

**Cursor** (`~/.cursor/mcp.json`, or `.cursor/mcp.json` in a project): the same `mcpServers` block as Claude Desktop.

Without uv, point `command` at the virtual environment's `statspad` (`C:\path\to\statspad\.venv\Scripts\statspad.exe`
on Windows, `.venv/bin/statspad` on macOS) with `"args": ["mcp"]`.

## When it can't answer

The client still starts and lists no tools, and the handshake's instructions and every tool call say why:

- Statspad isn't running → start it.
- Not paired, or revoked → `statspad mcp pair`.
- *AI clients (MCP)* is off → turn it on in setup.
- A tool's module is off, or macros weren't allowed → that tool is missing, and calling it says which.

## Protocol

JSON-RPC 2.0, one message per line (MCP stdio transport), protocol versions 2025-11-25, 2025-06-18, 2025-03-26 and
2024-11-05 (an unknown version gets the newest). `initialize`, `ping`, `tools/list` and `tools/call`; notifications
are accepted and not answered. Nothing but JSON-RPC is written to stdout. `statspad/mcp.py` implements it without an
SDK; `tests/test_mcp.py` covers the tools, the permissions, the module switch and revoking.
