# SPDX-License-Identifier: AGPL-3.0-or-later
"""Spoken replies, made on the PC so they work on any iPad (iOS 9's speechSynthesis is unreliable).

Engines, in order (all free and local, nothing leaves the PC):
1. Piper, a small neural voice (pip `piper-tts`, voice files in voices/, default en_US-lessac-medium).
2. The OS's own voices, from this OS's adapter (Windows: OneCore voices, Microsoft Mark / Zira / David, through WinRT
   in statspad/platform/windows_tts.py).
If neither works the iPad falls back to its own speechSynthesis.

The result is a WAV file kept in memory; the iPad fetches it from /tts with its session ticket and plays it in one
<audio> element, or the PC plays it on its default speakers ("pc" output).
"""
import io
import re
import threading
import time
import wave
from pathlib import Path

MAX_CHARS = 600

try:
    import numpy as np
except Exception:
    np = None


def speakable(text):
    """Text a voice can read: no markdown, markers, URLs or emoji; at most MAX_CHARS, cut at a sentence."""
    t = re.sub(r"\[\[[^\]]*\]\]", " ", text or "")
    t = re.sub(r"https?://\S+", " a link ", t)
    t = re.sub(r"[*_#`>|~]+", " ", t)
    t = re.sub(r"[\U0001F000-\U0001FFFF☀-➿]", " ", t)
    t = re.sub(r"(?<![\w.])-(?=\d)", "minus ", t)
    t = t.replace("°C", " degrees").replace("°", " degrees").replace("%", " percent")
    t = " ".join(t.split())
    if len(t) > MAX_CHARS:
        cut = t[:MAX_CHARS]
        end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
        t = cut[:end + 1] if end > 80 else cut
    return t.strip()


def wav_seconds(data):
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def wav_samples(data):
    """(int16 samples, rate) of a mono 16-bit WAV."""
    with wave.open(io.BytesIO(data), "rb") as w:
        raw, rate, ch, sw = w.readframes(w.getnframes()), w.getframerate(), w.getnchannels(), w.getsampwidth()
    if sw != 2:
        raise ValueError("16-bit WAV expected")
    x = np.frombuffer(raw, dtype="int16")
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1).astype("int16")
    return x, rate


class Piper:
    name = "Piper"

    def __init__(self, model):
        from piper import PiperVoice  # imported here: optional package
        self.voice = PiperVoice.load(str(model))
        self.label = "Piper · " + Path(model).stem.split("-")[1].capitalize()

    def synth(self, text):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            self.voice.synthesize_wav(text, w)
        return buf.getvalue()


class TTS:
    def __init__(self, cfg, root):
        t = cfg.get("tts") or {}
        self.enabled = t.get("enabled", True)
        self.voice_file = Path(root) / "voices" / (t.get("voice", "en_US-lessac-medium") + ".onnx")
        self.engine = None
        self.error = None
        self._lock = threading.Lock()
        self._loaded = False
        self._playing = None   # sounddevice stream while the PC speaks
        self._play_lock = threading.Lock()   # starting a stream and stop_pc() never interleave
        self._stops = 0                      # bumped by every stop_pc(): playback asked for before it never starts

    def load(self):
        """Blocking: picks the first engine that works (first call takes ~1 s for Piper)."""
        with self._lock:
            if self._loaded:
                return self.engine
            self._loaded = True
            if not self.enabled:
                self.error = "Spoken replies from the PC are off in config.json"
                return None
            errs = []
            if self.voice_file.exists():
                try:
                    self.engine = Piper(self.voice_file)
                    self.engine.synth("Ready.")  # warm up (the first sentence is slow)
                    return self.engine
                except Exception as e:
                    errs.append("Piper: %s" % str(e)[:80])
            else:
                errs.append("Piper voice %s not downloaded" % self.voice_file.name)
            try:
                from . import platform
                self.engine = platform.features().speech_engine()      # Windows: OneCore voices
                return self.engine
            except Exception as e:
                errs.append("System voices: %s" % str(e)[:80])
            self.error = "; ".join(errs)
            print("tts:", self.error)
            return None

    def status(self):
        if not self._loaded:
            return {"ready": False, "voice": None}
        return {"ready": self.engine is not None, "voice": self.engine.label if self.engine else None,
                "error": self.error if not self.engine else None}

    def synth(self, text):
        """Blocking: (wav bytes, seconds, voice label, ms) or None when there is nothing to say / no engine."""
        text = speakable(text)
        eng = self.load()
        if not text or not eng:
            return None
        t0 = time.perf_counter()
        with self._lock:
            data = eng.synth(text)
        return data, round(wav_seconds(data), 2), eng.label, round((time.perf_counter() - t0) * 1000)

    # ---------- PC speakers ----------
    def play_token(self):
        """Taken on the server loop when playback is asked for; play_pc() starts only if no stop_pc() came since."""
        return self._stops

    def play_pc(self, data, token=None, may_start=None):
        """Blocking: plays a WAV on the PC's default output; returns when done or stopped. It starts only if no
        stop_pc() came after token was taken and may_start() (the module's generation check) still says yes,
        checked right before playing, under the same lock as stop_pc(): a stop either comes first (nothing plays)
        or finds the stream and aborts it. Returns False when it didn't start."""
        import sounddevice as sd
        x, rate = wav_samples(data)
        done = threading.Event()
        pos = [0]

        def cb(out, frames, t, st):
            chunk = x[pos[0]:pos[0] + frames]
            out[:len(chunk), 0] = chunk
            out[len(chunk):, 0] = 0
            pos[0] += frames
            if pos[0] >= len(x):
                raise sd.CallbackStop

        s = sd.OutputStream(samplerate=rate, channels=1, dtype="int16", callback=cb, finished_callback=done.set)
        with self._play_lock:
            go = (token is None or token == self._stops) and (may_start is None or may_start())
            if go:
                self._playing = s
                s.start()
        if go:
            done.wait(len(x) / float(rate) + 5)
        try:
            s.close()
        except Exception:
            pass
        with self._play_lock:
            if self._playing is s:
                self._playing = None
        return go

    def stop_pc(self):
        """Stops what the PC is saying, and anything asked for before this call that hasn't started yet."""
        with self._play_lock:
            self._stops += 1
            s = self._playing
            if s is not None:
                try:
                    s.abort()
                except Exception:
                    pass
