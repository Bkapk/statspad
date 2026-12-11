# SPDX-License-Identifier: AGPL-3.0-or-later
"""Statsy's AI providers over plain HTTPS (W6). The installed-CLI path (Claude Code, Codex) stays in assistant.py.

One interface for every provider: reply(call, system, prompt, model, key, on_delta, timeout) streams the answer,
calls on_delta(text so far) for each piece, and returns the whole text, or raises ProviderError with a short message
for the screen. call is a Call: the HTTP session, and the response in flight, which cancel() closes (Stop). The prompt, the system text, the action allowlist and the [[run:]] / [[todo:]] marker rules are built in
assistant.py and are the same for every provider; a provider only carries text.

- Ollama: a local model on this PC (http://127.0.0.1:11434). No account, nothing leaves the PC. Plain HTTP (Ollama
  has no TLS): the prompt crosses loopback unencrypted, readable by programs on this PC, never by the network. The
  URL is fixed to loopback; nothing (config, setup) points it elsewhere.
- OpenAI, Anthropic: the user's own API key, read from the OS keychain for each request and sent only in the auth
  header to the provider's own HTTPS address. Never logged, never in an error message, never sent to a screen.
No SDKs: aiohttp, which the server already uses, is enough for one streaming request.
"""
import json

import aiohttp

MAX_TOKENS = 600                 # replies are one to three sentences; this is a ceiling, not a target
OLLAMA_URL = "http://127.0.0.1:11434"
# Used when setup saved no model: a small, fast model per provider. config.json "assistant.models" overrides them.
DEFAULT_MODELS = {"openai": "gpt-5-mini", "anthropic": "claude-haiku-5-5"}


class Call:
    """One question in flight: the session it uses, and its response once the provider answers."""

    def __init__(self, session):
        self.session, self.resp, self.cancelled = session, None, False

    def cancel(self):
        self.cancelled = True
        if self.resp is not None:
            self.resp.close()                 # the stream ends here; the reply comes back as "stopped"


async def _lines(resp):
    """The response body, line by line (NDJSON and server-sent events both are line-based)."""
    buf = b""
    async for chunk in resp.content.iter_any():
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            yield line.decode("utf-8", "replace").rstrip("\r")
    if buf:
        yield buf.decode("utf-8", "replace")


DONE = object()                  # _events: OpenAI's "data: [DONE]", the end of a complete stream


class ProviderError(Exception):
    pass


CUT = "%s: the answer was cut off, so nothing was done. Ask again."


class Cut(ProviderError):
    """The provider finished the stream but says the answer didn't end naturally (a token limit, a content filter,
    a refusal, a tool call, no reason at all). text is what came: it may be shown with the note, never acted on."""

    def __init__(self, who, text=""):
        ProviderError.__init__(self, CUT % who)
        self.text = text


def _cut(who):
    return ProviderError(CUT % who)


# The only stop reasons that mean "the model finished its answer". Anything else (or none): Cut, no markers.
NATURAL = {"ollama": ("stop",), "openai": ("stop",), "anthropic": ("end_turn", "stop_sequence")}


def _unreadable(who):
    return ProviderError("%s: the answer couldn't be read, so nothing was done. Ask again." % who)


UNCLEAN = "%s: the answer wasn't clean, so nothing was done. Ask again."


def _unclean(who):
    """Content or a second stop reason after the stop: the stream is a one-way state machine, and this broke it."""
    return ProviderError(UNCLEAN % who)


async def _events(resp, who):
    """Server-sent events: the JSON object of each "data:" line, then DONE for "[DONE]". A data line that isn't a
    JSON object is an unreadable answer (ProviderError), never skipped."""
    async for line in _lines(resp):
        if not line.startswith("data:"):
            continue                     # "event:" names, comments, keep-alives, blank separators
        data = line[5:].strip()
        if data == "[DONE]":
            yield DONE
            return
        try:
            ev = json.loads(data)
        except ValueError:
            raise _unreadable(who)
        if not isinstance(ev, dict):
            raise _unreadable(who)
        yield ev


HTTP_REASONS = {400: "the request was refused", 401: "the API key was refused",
                403: "the API key isn't allowed to use this model", 404: "model not found",
                408: "the request timed out", 413: "the question was too long",
                429: "rate limit or no credit left"}


def _http_error(resp, who):
    """A fixed reason for a refused request, by status code only. The provider's own error text is never passed
    on: it can quote the request (and so the key or the prompt), and it goes to screens."""
    s = resp.status
    text = HTTP_REASONS.get(s) or ("the service had a problem" if 500 <= s < 600 else "the request failed")
    return ProviderError("%s: %s (HTTP %d)" % (who, text, s))


def _reported(who):
    """The provider reported an error in the middle of its answer: a fixed message, not its text."""
    return ProviderError("%s reported an error while answering, so nothing was done. Ask again." % who)


class Provider:
    id = name = ""
    needs_key = False

    def problem(self, model, key):
        """Why it can't answer now (shown on the screen), or None."""
        return None

    async def reply(self, call, system, prompt, model, key, on_delta, timeout):
        raise NotImplementedError

    async def _post(self, call, url, headers, body, timeout):
        try:
            # no redirects: aiohttp drops Authorization on a cross-host redirect, but not Anthropic's x-api-key
            call.resp = await call.session.post(url, json=body, headers=headers, allow_redirects=False,
                                                timeout=aiohttp.ClientTimeout(total=timeout, sock_connect=5))
            return call.resp
        except aiohttp.ClientConnectorError:
            raise ProviderError(self.unreachable)
        except aiohttp.ClientError as e:
            raise ProviderError("%s: %s" % (self.name, type(e).__name__))       # the class name only

    unreachable = "Couldn't reach the provider"


class Ollama(Provider):
    id, name = "ollama", "Ollama"
    url = OLLAMA_URL
    unreachable = "Ollama isn't running on this PC. Start it, or pick another AI in setup."

    def problem(self, model, key):
        return None if model else "Pick an Ollama model in setup"

    async def reply(self, call, system, prompt, model, key, on_delta, timeout):
        body = {"model": model, "stream": True, "options": {"num_predict": MAX_TOKENS},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        resp = await self._post(call, self.url + "/api/chat", {}, body, timeout)
        async with resp:
            if resp.status != 200:
                raise _http_error(resp, self.name)
            out = ""
            async for line in _lines(resp):
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    raise _unreadable(self.name)
                if not isinstance(ev, dict):
                    raise _unreadable(self.name)
                if ev.get("error"):
                    raise _reported(self.name)
                msg = ev.get("message")
                piece = msg.get("content") if isinstance(msg, dict) else None
                if msg is not None and not isinstance(piece, (str, type(None))):
                    raise _unreadable(self.name)
                if piece:
                    out += piece
                    await on_delta(out)
                if ev.get("done") is True:      # Ollama's own end of the stream; done_reason says why it ended
                    if ev.get("done_reason") in NATURAL[self.id]:
                        return out
                    raise Cut(self.name, out)   # "length" (the token limit), "load", none: not a finished answer
            raise _cut(self.name)


class OpenAI(Provider):
    id, name, needs_key = "openai", "OpenAI", True
    url = "https://api.openai.com"
    unreachable = "Couldn't reach OpenAI. Check the PC's internet connection."

    def problem(self, model, key):
        return None if key else "No OpenAI key yet: add it in setup"

    async def reply(self, call, system, prompt, model, key, on_delta, timeout):
        body = {"model": model, "stream": True, "max_completion_tokens": MAX_TOKENS,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        resp = await self._post(call, self.url + "/v1/chat/completions", {"Authorization": "Bearer " + key}, body,
                                timeout)
        async with resp:
            if resp.status != 200:
                raise _http_error(resp, self.name)
            out, finish = "", None
            async for ev in _events(resp, self.name):
                if ev is DONE:                  # "data: [DONE]" ends the stream; finish_reason says why the answer did
                    if finish in NATURAL[self.id]:
                        return out
                    raise Cut(self.name, out)   # "length", "content_filter", "tool_calls", or never given
                if ev.get("error"):
                    raise _reported(self.name)
                choices = ev.get("choices") or []
                if not isinstance(choices, list):
                    raise _unreadable(self.name)
                for ch in choices:
                    delta = ch.get("delta") if isinstance(ch, dict) else None
                    piece = delta.get("content") if isinstance(delta, dict) else None
                    if not isinstance(ch, dict) or not isinstance(piece, (str, type(None))):
                        raise _unreadable(self.name)
                    reason = ch.get("finish_reason")
                    if reason is not None and not isinstance(reason, str):
                        raise _unreadable(self.name)
                    if finish is not None and (piece or reason is not None):
                        raise _unclean(self.name)   # text or a second reason after the stop: one-way, first is final
                    if piece:
                        out += piece
                        await on_delta(out)
                    if reason is not None:
                        finish = reason             # the stop: from here on only metadata (no text, no reason)
            raise _cut(self.name)


class Anthropic(Provider):
    id, name, needs_key = "anthropic", "Anthropic", True
    url = "https://api.anthropic.com"
    version = "2023-06-01"
    unreachable = "Couldn't reach Anthropic. Check the PC's internet connection."

    def problem(self, model, key):
        return None if key else "No Anthropic key yet: add it in setup"

    async def reply(self, call, system, prompt, model, key, on_delta, timeout):
        body = {"model": model, "stream": True, "max_tokens": MAX_TOKENS, "system": system,
                "messages": [{"role": "user", "content": prompt}]}
        resp = await self._post(call, self.url + "/v1/messages",
                                {"x-api-key": key, "anthropic-version": self.version}, body, timeout)
        async with resp:
            if resp.status != 200:
                raise _http_error(resp, self.name)
            out, stop = "", None
            async for ev in _events(resp, self.name):
                t = ev.get("type") if ev is not DONE else None
                if t == "error":
                    raise _reported(self.name)
                if stop is not None and t in ("content_block_start", "content_block_delta", "message_start"):
                    raise _unclean(self.name)   # content after the stop: one-way, nothing comes back
                if t == "content_block_delta":
                    d = ev.get("delta")
                    if not isinstance(d, dict) or not isinstance(d.get("text", ""), str):
                        raise _unreadable(self.name)
                    if d.get("type") == "text_delta":
                        out += d.get("text", "")
                        await on_delta(out)
                elif t == "message_delta":      # carries the stop_reason, just before message_stop
                    d = ev.get("delta")
                    if not isinstance(d, dict) or not isinstance(d.get("stop_reason"), (str, type(None))):
                        raise _unreadable(self.name)
                    if d.get("stop_reason") is not None:
                        if stop is not None:
                            raise _unclean(self.name)   # a second stop reason: the first one is final
                        stop = d["stop_reason"]
                elif t == "message_stop":       # Anthropic's own end of the message; stop_reason says why
                    if stop in NATURAL[self.id]:
                        return out
                    raise Cut(self.name, out)   # "max_tokens", "refusal", "pause_turn", "tool_use", none
            raise _cut(self.name)


HTTP = {p.id: p for p in (Ollama(), OpenAI(), Anthropic())}


def label(provider, model):
    p = HTTP.get(provider)
    return "%s · %s" % (p.name, model) if p and model else (p.name if p else "")
