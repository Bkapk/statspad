# SPDX-License-Identifier: AGPL-3.0-or-later
"""Push-to-talk for the iPad: iOS 9 Safari can't use a microphone, so the PC records.

The iPad sends voice start/stop over its signed-in WebSocket. The PC records its default
microphone into memory (never to disk, at most 30 s), streams the input level so the iPad can draw
the orb, then sends the clip to a local whisper.cpp server and returns the text.

Speech engine, in order:
1. OpenWhispr's own whisper.cpp server, which OpenWhispr keeps running on 127.0.0.1:8178 with the model
   and GPU settings you chose there (config "voice.whisper_url").
2. If that isn't running: the same whisper-server program and model that OpenWhispr installed, started
   by the deck on 127.0.0.1:8179 and stopped when the deck stops.
Nothing leaves the PC.

Conversation mode keeps the mic open and cuts it into utterances with a small energy-based voice activity
detector (Segmenter): speech starts after ~120 ms above the noise floor and ends after ~0.8 s of quiet.
Only those utterances are transcribed and sent to the model. While the deck thinks or speaks, mic input
is dropped (pause/resume), so the deck never hears itself.
"""
import io
import json
import math
import os
import queue
import re
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
import wave
from pathlib import Path

from . import net, paths

RATE = 16000
MAX_SECONDS = 30
MIN_SECONDS = 0.35
SILENT_PEAK = 16   # loudest sample below this (of 32768) = the mic delivered silence (muted, no gain, wrong input)

try:
    import numpy as np
    import sounddevice as sd
    AVAILABLE = True
except Exception:  # packages missing or no PortAudio
    np = sd = None
    AVAILABLE = False


def level_of(chunk_int16):
    """0..1 loudness for the orb: RMS in dBFS mapped from -60 dB (silence) to -10 dB (loud speech)."""
    if chunk_int16 is None or not len(chunk_int16):
        return 0.0
    x = chunk_int16.astype("float32") / 32768.0
    rms = float(math.sqrt(float((x * x).mean()) or 1e-12))
    db = 20 * math.log10(max(rms, 1e-6))
    return round(max(0.0, min(1.0, (db + 60) / 50)), 3)


def mic_privacy():
    """'Deny' if Windows Settings > Privacy > Microphone blocks desktop apps, else 'Allow' (None if unknown)."""
    try:
        import winreg
    except ImportError:
        return None
    base = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    seen = []
    for root, sub in ((winreg.HKEY_LOCAL_MACHINE, base), (winreg.HKEY_CURRENT_USER, base),
                      (winreg.HKEY_CURRENT_USER, base + r"\NonPackaged")):
        try:
            with winreg.OpenKey(root, sub) as k:
                seen.append(winreg.QueryValueEx(k, "Value")[0])
        except OSError:
            pass
    if not seen:
        return None
    return "Deny" if "Deny" in seen else "Allow"


def clean_name(n):
    return " ".join(str(n).split())[:120]


def inputs():
    """Microphones Windows has active right now: [(name, sounddevice index)], WASAPI names (full length)."""
    if not AVAILABLE:
        return []
    try:
        apis = sd.query_hostapis()
        wasapi = next((i for i, h in enumerate(apis) if "WASAPI" in h["name"]), None)
        out, seen = [], set()
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0 and (wasapi is None or d["hostapi"] == wasapi):
                n = clean_name(d["name"])
                if n not in seen and "bthhfenum" not in n and n != "Input ()":
                    seen.add(n)
                    out.append((n, i))
        return out
    except Exception:
        return []


def default_input():
    try:
        return clean_name(sd.query_devices(kind="input")["name"])
    except Exception:
        return None


class Segmenter:
    """Cuts a 16 kHz int16 stream into utterances; feed() returns the utterances that ended in that chunk.

    Per 30 ms frame: loudness in dBFS against an adaptive noise floor (threshold = floor + 12 dB, at least
    -50 dBFS). Speech starts after start_ms of loud frames (keeping preroll_ms before it so the first
    syllable isn't cut) and ends after end_ms of quiet or at max_s. Bursts with under min_ms of sound
    (a cough, a click) are dropped."""
    FRAME = 480  # 30 ms at 16 kHz
    CALIBRATE = 15  # 0.45 s

    def __init__(self, start_ms=120, end_ms=800, min_ms=300, max_s=20, preroll_ms=300):
        f = 30.0
        self.start_n = max(1, int(round(start_ms / f)))
        self.end_n = max(1, int(round(end_ms / f)))
        self.min_n = int(round(min_ms / f))
        self.max_n = int(max_s * 1000 / f)
        self.pre_n = int(round(preroll_ms / f))
        self.floor = -60.0
        self.frames = 0  # the first CALIBRATE frames only learn the room's noise floor (a fan, a hum)
        self.reset()

    def reset(self):
        """Forget any half-heard speech (used when listening resumes after the deck spoke)."""
        self.rest = None
        self.pre, self.cur = [], []
        self.speaking, self.loud_run, self.quiet_run = False, 0, 0

    @staticmethod
    def db(frame):
        x = frame.astype("float32") / 32768.0
        return 20 * math.log10(max(math.sqrt(float((x * x).mean())), 1e-6))

    def threshold(self):
        return max(-50.0, self.floor + 12.0)

    def feed(self, x):
        out = []
        if x is None or not len(x):
            return out
        if self.rest is not None and len(self.rest):
            x = np.concatenate([self.rest, x])
        n = len(x) // self.FRAME
        self.rest = x[n * self.FRAME:]
        for i in range(n):
            fr = x[i * self.FRAME:(i + 1) * self.FRAME]
            d = self.db(fr)
            loud = d > self.threshold()
            self.frames += 1
            if self.frames <= self.CALIBRATE:
                self.floor = min(-38.0, max(-80.0, self.floor + (d - self.floor) * 0.3))
                continue
            if not self.speaking:
                # noise floor: learned only outside speech, falls fast, rises slowly
                self.floor += (d - self.floor) * (0.3 if d < self.floor else 0.02)
                self.floor = min(-38.0, max(-80.0, self.floor))
                self.pre.append(fr)
                if len(self.pre) > self.pre_n + self.start_n:
                    self.pre.pop(0)
                self.loud_run = self.loud_run + 1 if loud else 0
                if self.loud_run >= self.start_n:
                    self.speaking, self.cur, self.pre, self.quiet_run = True, list(self.pre), [], 0
            else:
                self.cur.append(fr)
                self.quiet_run = 0 if loud else self.quiet_run + 1
                if self.quiet_run >= self.end_n or len(self.cur) >= self.max_n:
                    sound = len(self.cur) - self.quiet_run - self.pre_n
                    keep = len(self.cur) - max(0, self.quiet_run - 7)  # keep ~200 ms of the quiet tail
                    if sound >= self.min_n:
                        out.append(np.concatenate(self.cur[:keep]))
                    self.speaking, self.cur, self.loud_run, self.quiet_run = False, [], 0, 0
        return out


def resample(x, src, dst=RATE):
    if src == dst or not len(x):
        return x
    n = int(len(x) * dst / src)
    idx = np.linspace(0, len(x) - 1, n)
    return np.interp(idx, np.arange(len(x)), x.astype("float32")).astype("int16")


def to_wav(pcm_int16, rate=RATE):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm_int16.tobytes() if hasattr(pcm_int16, "tobytes") else bytes(pcm_int16))
    return buf.getvalue()


def read_wav(path):
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("test wav must be 16-bit")
        raw, rate, ch = w.readframes(w.getnframes()), w.getframerate(), w.getnchannels()
    x = np.frombuffer(raw, dtype="int16")
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1).astype("int16")
    return resample(x, rate)


NOISE = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*")  # [BLANK_AUDIO], (music), *coughs*


def clean_text(t):
    t = NOISE.sub(" ", t or "")
    t = " ".join(t.split())
    return "" if t.lower().strip(" .!?") in ("", "you", "thank you", "thanks for watching") else t


def multipart(fields, file_name, file_bytes):
    b = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode())
    parts.append(('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n'
                  'Content-Type: audio/wav\r\n\r\n' % (b, file_name)).encode() + file_bytes + b"\r\n")
    parts.append(("--%s--\r\n" % b).encode())
    return b"".join(parts), "multipart/form-data; boundary=" + b


def port_open(url, timeout=0.3):
    u = urllib.parse.urlparse(url)
    try:
        with socket.create_connection((u.hostname, u.port or 80), timeout=timeout):
            return True
    except OSError:
        return False


def openwhispr_paths():
    """whisper-server program and model that OpenWhispr installed, GPU build first."""
    appdata, local = Path(os.environ.get("APPDATA", "")), Path(os.environ.get("LOCALAPPDATA", ""))
    exes = [appdata / "open-whispr/bin/whisper-cuda/whisper-server-win32-x64-cuda.exe",
            local / "Programs/OpenWhispr/resources/bin/whisper-server-win32-x64.exe"]
    models_dir = Path.home() / ".cache/openwhispr/whisper-models"
    want = "small"
    env = appdata / "open-whispr/.env"
    if env.exists():
        m = re.search(r"^LOCAL_WHISPER_MODEL=(\S+)", env.read_text(encoding="utf-8", errors="replace"), re.M)
        if m:
            want = m.group(1)
    models = sorted(models_dir.glob("ggml-*.bin")) if models_dir.is_dir() else []
    model = next((p for p in models if p.stem == "ggml-" + want), models[0] if models else None)
    exe = next((p for p in exes if p.exists()), None)
    return exe, model


class Voice:
    def __init__(self, cfg):
        v = cfg.get("voice") or {}
        self.enabled = v.get("enabled", True) and AVAILABLE
        self.url = v.get("whisper_url", "http://127.0.0.1:8178/inference")
        self.own_port = int(v.get("fallback_port", 8179))
        self.device = v.get("device")            # None = Windows default input (config); Settings may pick one by name
        self.mic = None                           # name chosen in Settings > Voice, checked against inputs()
        self.peak = self.last_peak = 0
        self.code = None                          # why the last start/stop failed: no_mic, denied, silent, engine
        self.fake_wav = paths.env("VOICE_FAKE_WAV")  # tests only: use a file instead of the mic
        self.state, self.engine = "idle", None
        self.level = 0.0
        self._chunks, self._rate, self._stream, self._started = [], RATE, None, 0.0
        self._lock = threading.Lock()
        self.own = None                           # our own whisper-server process (fallback only)
        self.continuous = False                   # conversation mode: VAD cuts the stream into utterances
        self.paused = False                       # conversation mode: input dropped while the deck thinks/speaks
        self.seg = Segmenter()
        self.utterances = queue.Queue()
        self.heard = 0.0                          # monotonic time speech was last detected

    def status(self):
        if not AVAILABLE:
            return "Voice needs the sounddevice and numpy packages (install Statspad's packages again)"
        if not (self.enabled or self.fake_wav):
            return "Voice is off in config.json"
        return None

    # ---------- recording ----------
    def _callback(self, indata, frames, t, st):
        x = indata[:, 0].copy() if indata.ndim > 1 else indata.copy()
        if self.continuous:
            self._feed(x, self._rate)
            return
        with self._lock:
            self._chunks.append(x)
        if len(x):
            self.peak = max(self.peak, int(np.abs(x.astype("int32")).max()))
        self.level = level_of(x)

    def _feed(self, x, rate):
        """Conversation mode: level for the orb, VAD, finished utterances into the queue."""
        if self.paused:
            self.level = 0.0
            return
        if len(x):
            self.peak = max(self.peak, int(np.abs(x.astype("int32")).max()))
        self.level = level_of(x)
        with self._lock:
            for u in self.seg.feed(resample(x, rate)):
                self.utterances.put(u)
            if self.seg.speaking:
                self.heard = time.monotonic()

    def pause(self):
        """Conversation mode: ignore the mic (the deck is thinking or speaking)."""
        self.paused = True
        self.level = 0.0

    def resume(self):
        """Conversation mode: listen again, dropping anything half-heard or queued meanwhile."""
        with self._lock:
            self.seg.reset()
            while not self.utterances.empty():
                self.utterances.get_nowait()
        self.heard = time.monotonic()
        self.paused = False

    def next_utterance(self):
        try:
            return self.utterances.get_nowait()
        except queue.Empty:
            return None

    def start(self, continuous=False):
        """Begin recording (continuous: conversation mode with VAD). Returns None or an error string."""
        if self.status():
            return self.status()
        if self.state != "idle":
            return "Already " + self.state
        self._chunks, self.level, self._started, self.peak, self.code = [], 0.0, time.monotonic(), 0, None
        self.continuous, self.paused, self.heard = continuous, False, time.monotonic()
        self.seg = Segmenter()
        self.utterances = queue.Queue()
        if self.fake_wav:
            self.state = "listening"
            if continuous:  # tests: the whole file goes through the VAD, then 1 s of quiet
                self._feed(read_wav(self.fake_wav), RATE)
                self._feed(np.zeros(RATE, dtype="int16"), RATE)
            return None
        device = self.device
        if self.mic:
            device = dict(inputs()).get(self.mic)
            if device is None:
                self.code = "no_mic"
                return "The microphone picked in Settings (%s) isn't connected" % self.mic
        elif not default_input():
            self.code = "no_mic"
            return "The PC has no microphone"
        if mic_privacy() == "Deny":
            self.code = "denied"
            return "Windows blocks the microphone: Settings > Privacy & security > Microphone > let desktop apps use it"
        if not (port_open(self.url) or (self.own and self.own.poll() is None) or openwhispr_paths()[0]):
            self.code = "engine"
            return "Speech engine is down: start OpenWhispr on the PC"
        last = None
        for rate in (RATE, None):
            try:
                kw = {"samplerate": rate} if rate else {}
                s = sd.InputStream(device=device, channels=1, dtype="int16", blocksize=0, callback=self._callback, **kw)
                s.start()
                self._stream, self._rate = s, int(s.samplerate)
                self.state = "listening"
                return None
            except Exception as e:
                last = e
        self.code = "no_mic"
        return "Couldn't open the PC microphone: %s" % str(last)[:120]

    def elapsed(self):
        return time.monotonic() - self._started if self.state == "listening" else 0.0

    def stop(self):
        """Stop recording; returns 16 kHz mono int16 samples (numpy) or None when cancelled/too short."""
        if self.state != "listening":
            return None
        s, self._stream = self._stream, None
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception:
                pass
        with self._lock:
            chunks, self._chunks = self._chunks, []
        self.level, self.last_peak = 0.0, self.peak
        if self.fake_wav:
            return read_wav(self.fake_wav)
        if not chunks:
            return None
        return resample(np.concatenate(chunks), self._rate)

    def silent(self):
        """True when the last recording was digital near-silence (not just a quiet room)."""
        return not self.fake_wav and self.last_peak < SILENT_PEAK

    def cancel(self):
        self.stop()
        self.continuous = self.paused = False
        self.state = "idle"

    # ---------- speech to text ----------
    def _ensure_engine(self):
        """URL of a running whisper.cpp server: OpenWhispr's, else our own copy of it."""
        if port_open(self.url):
            self.engine = "OpenWhispr (whisper.cpp, local)"
            return self.url
        own_url = "http://127.0.0.1:%d/inference" % self.own_port
        if self.own and self.own.poll() is None and port_open(own_url):
            return own_url
        exe, model = openwhispr_paths()
        if not exe or not model:
            self.code = "engine"
            raise RuntimeError("Speech engine is down: start OpenWhispr on the PC")
        self.own = subprocess.Popen(
            [str(exe), "--model", str(model), "--host", "127.0.0.1", "--port", str(self.own_port), "--language", "en"],
            cwd=str(exe.parent), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        deadline = time.time() + 25
        while time.time() < deadline:
            if self.own.poll() is not None:
                self.code = "engine"
                raise RuntimeError("OpenWhispr's speech engine wouldn't start")
            if port_open(own_url):
                self.engine = "Statspad's copy of OpenWhispr's whisper.cpp (%s)" % model.stem.replace("ggml-", "")
                return own_url
            time.sleep(0.25)
        self.code = "engine"
        raise RuntimeError("Speech engine took too long to start")

    def transcribe(self, pcm, language="en"):
        """Blocking: returns (text, engine, ms)."""
        t0 = time.perf_counter()
        url = self._ensure_engine()
        fields = {"response_format": "json", "temperature": "0"}
        if language and language != "auto":
            fields["language"] = language
        body, ctype = multipart(fields, "deck.wav", to_wav(pcm))
        req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype})
        with net.urlopen(req, 20) as r:
            text = json.loads(r.read().decode("utf-8", "replace")).get("text", "")
        return clean_text(text), self.engine, round((time.perf_counter() - t0) * 1000)

    def close(self):
        self.cancel()
        if self.own and self.own.poll() is None:
            self.own.kill()
