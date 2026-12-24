#!/usr/bin/env python3
"""Sound engine for Pixel2Motion: a sound sheet (JSON) in, an SFX stem and a motif stem out.

Everything starts from real recordings (assets/sounds, all CC0): hits are placed, whooshes are
performed from room air or water, pads are smeared out of played notes. Only numpy is needed.

All times in a sheet are milliseconds on the choreography clock, the same clock as `?t=<ms>`.
See references/sound-design.md for the sheet format. The command line tools are render_sound.py,
compose_motif.py, add_sound.py and export_video.py.
"""
from __future__ import annotations

import difflib
import json
import math
import re
import shutil
import struct
import subprocess
import tempfile
import wave
import zlib
from pathlib import Path

import numpy as np

SR = 48000
ASSETS = Path(__file__).resolve().parent.parent / "assets" / "sounds"
REF = 0.1  # amplitude that "level 0" stands for before mastering


class SheetError(ValueError):
    """A sound sheet that cannot be rendered; the message says what to change."""


# ------------------------------------------------------------------------------------------- basics
def gain(d: float) -> float:
    return 10.0 ** (d / 20.0)


def to_db(a: float) -> float:
    return 20.0 * math.log10(max(float(a), 1e-9))


def samps(t: float) -> int:
    return max(0, int(round(t * SR)))


def stereo(x: np.ndarray) -> np.ndarray:
    return np.repeat(x[:, None], 2, axis=1) if x.ndim == 1 else x


def fit(x: np.ndarray, n: int) -> np.ndarray:
    if len(x) >= n:
        return x[:n]
    return np.concatenate([x, np.zeros((n - len(x),) + x.shape[1:])])


def _times(env: np.ndarray, x: np.ndarray) -> np.ndarray:
    return x * (env[:, None] if x.ndim == 2 else env)


def fades(x: np.ndarray, fin: float = 0.0, fout: float = 0.0) -> np.ndarray:
    g = np.ones(len(x))
    a, b = min(samps(fin), len(x)), min(samps(fout), len(x))
    if a > 1:
        g[:a] *= 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, a))
    if b > 1:
        g[-b:] *= 0.5 + 0.5 * np.cos(np.linspace(0, np.pi, b))
    return _times(g, x)


def _fast_len(n: int) -> int:
    best = 1 << max(1, (n - 1).bit_length())
    for p5 in (1, 5, 25, 125):
        for p3 in (1, 3, 9, 27, 81):
            m = p5 * p3
            while m < n:
                m *= 2
            best = min(best, m)
    return best


# ------------------------------------------------------------------------------------------ wav files
def read_audio(path: Path) -> tuple[np.ndarray, int]:
    """PCM/float WAV with the standard library; any other format goes through ffmpeg."""
    raw = Path(path).read_bytes()
    if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        if not shutil.which("ffmpeg"):
            raise SheetError(f"{path} is not a WAV file and ffmpeg is not installed to convert it")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "a.wav"
            cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(path), "-ac", "2", "-ar", str(SR), "-c:a", "pcm_f32le", str(out)]
            done = subprocess.run(cmd, capture_output=True, text=True)
            if done.returncode:
                raise SheetError(f"ffmpeg could not read {path}: {done.stderr.strip()[:200]}")
            raw = out.read_bytes()
    pos, fmt, data = 12, None, b""
    while pos + 8 <= len(raw):
        tag, size = raw[pos:pos + 4], struct.unpack("<I", raw[pos + 4:pos + 8])[0]
        body = raw[pos + 8:pos + 8 + size]
        if tag == b"fmt ":
            code, channels, rate, _, _, bits = struct.unpack("<HHIIHH", body[:16])
            if code == 0xFFFE:
                code = struct.unpack("<H", body[24:26])[0]
            fmt = (code, channels, rate, bits)
        elif tag == b"data":
            data = body
        pos += 8 + size + (size & 1)
    if fmt is None:
        raise SheetError(f"{path} has no fmt chunk")
    code, channels, rate, bits = fmt
    data = data[: len(data) // (channels * bits // 8) * (channels * bits // 8)]
    if code == 3:
        x = np.frombuffer(data, "<f4" if bits == 32 else "<f8").astype(float)
    elif bits == 8:
        x = np.frombuffer(data, np.uint8) / 128.0 - 1.0
    elif bits == 24:
        b = np.frombuffer(data, np.uint8).reshape(-1, 3).astype(np.int32)
        x = (((b[:, 0] | b[:, 1] << 8 | b[:, 2] << 16) ^ 0x800000) - 0x800000) / 8388608.0
    else:
        x = np.frombuffer(data, f"<i{bits // 8}") / float(1 << (bits - 1))
    return x.reshape(-1, channels), rate


def write_wav(path: Path, x: np.ndarray, bits: int = 24) -> None:
    """48 kHz PCM. 24-bit by default; 16-bit gets triangular dither."""
    x = stereo(x)
    full = (1 << (bits - 1)) - 1
    y = x * full
    if bits == 16:
        rng = np.random.default_rng(1)
        y = y + (rng.random(y.shape) - rng.random(y.shape)) * (np.abs(x).max(axis=1, keepdims=True) > 1e-6)
    i = np.clip(np.round(y), -full - 1, full).astype(np.int32)
    if bits == 24:
        body = (i.reshape(-1, 1) >> np.array([0, 8, 16]) & 255).astype(np.uint8).tobytes()
    else:
        body = i.astype("<i2").tobytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(bits // 8)
        w.setframerate(SR)
        w.writeframes(body)


# -------------------------------------------------------------------------------------------- filters
def _biquad(kind: str, f0: float, n: int, q: float = 0.7071, boost: float = 0.0) -> np.ndarray:
    """Frequency response of an RBJ biquad on an n-point rfft grid."""
    z = np.exp(-2j * np.pi * np.fft.rfftfreq(n))
    w = 2 * np.pi * min(max(f0, 10.0), SR * 0.49) / SR
    c, al = math.cos(w), math.sin(w) / (2 * q)
    a = (1 + al, -2 * c, 1 - al)
    if kind == "lp":
        b = ((1 - c) / 2, 1 - c, (1 - c) / 2)
    elif kind == "hp":
        b = ((1 + c) / 2, -(1 + c), (1 + c) / 2)
    else:  # bell
        amp = 10 ** (boost / 40)
        b, a = (1 + al * amp, -2 * c, 1 - al * amp), (1 + al / amp, -2 * c, 1 - al / amp)
    return (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)


def eq(x: np.ndarray, hp: float = 0.0, lp: float = 0.0, steep: bool = False) -> np.ndarray:
    """Causal low cut and/or high cut: 12 dB per octave, or 24 with steep=True."""
    if not hp and not lp or not len(x):
        return x
    n = _fast_len(len(x) + samps(0.25))
    h = np.ones(n // 2 + 1, complex)
    for kind, f in (("hp", hp), ("lp", lp)):
        if f:
            for q in ((0.5412, 1.3066) if steep else (0.7071,)):
                h = h * _biquad(kind, f, n, q)
    spec = np.fft.rfft(x, n, axis=0)
    return np.fft.irfft(spec * (h[:, None] if x.ndim == 2 else h), n, axis=0)[: len(x)]


_K = (((1.53512485958697, -2.69169618940638, 1.19839281085285), (1.0, -1.69065929318241, 0.73248077421585)),
      ((1.0, -2.0, 1.0), (1.0, -1.99004745483398, 0.99007225036621)))


def _k_weight(x: np.ndarray) -> np.ndarray:
    """ITU-R BS.1770 weighting: how loud something is heard, not how much voltage it has."""
    n = _fast_len(len(x) + samps(0.25))
    z = np.exp(-2j * np.pi * np.fft.rfftfreq(n))
    h = np.ones(len(z), complex)
    for b, a in _K:
        h = h * (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)
    return np.fft.irfft(np.fft.rfft(stereo(x), n, axis=0) * h[:, None], n, axis=0)[: len(x)]


def _moving_power(x: np.ndarray, win: float) -> np.ndarray:
    w = max(1, samps(win))
    p = np.mean(stereo(x) ** 2, axis=1)
    c = np.concatenate([[0.0], np.cumsum(np.concatenate([p, np.zeros(max(0, w - len(p)))]))])
    return np.maximum(c[w:] - c[:-w], 0) / w


def loudest(x: np.ndarray, win: float = 0.05) -> float:
    """Heard level (dB) of the loudest 50 ms."""
    return 10 * math.log10(max(float(_moving_power(_k_weight(x), win).max()), 1e-12)) if len(x) else -120.0


def lufs(x: np.ndarray) -> float:
    """Integrated loudness, BS.1770-4 with both gates."""
    p = 2 * _moving_power(_k_weight(x), 0.4)[:: samps(0.1)]
    p = p[p > 10 ** ((-70 + 0.691) / 10)]
    if not len(p):
        return -120.0
    keep = p[p > p.mean() * 0.1]
    return -0.691 + 10 * math.log10(keep.mean())


def true_peak(x: np.ndarray) -> float:
    """Peak between the samples (4x oversampled), dB."""
    if not len(x):
        return -120.0
    n = _fast_len(len(x) + 256)
    y = np.fft.irfft(np.fft.rfft(x, n, axis=0), 4 * n, axis=0) * 4
    return to_db(np.abs(y).max())


# --------------------------------------------------------------------------------------- pitch and time
def repitch(x: np.ndarray, ratio: float) -> np.ndarray:
    """Varispeed like tape: ratio 2 is an octave up and half as long."""
    if abs(ratio - 1) < 1e-5 or len(x) < 8:
        return x
    pad = 2048
    y = np.concatenate([np.zeros((pad,) + x.shape[1:]), x, np.zeros((pad,) + x.shape[1:])])
    n = _fast_len(len(y))
    m = int(round(n / ratio))
    spec = np.fft.rfft(y, n, axis=0)[: m // 2 + 1]
    z = np.fft.irfft(spec, m, axis=0) * (m / n)
    a = int(round(pad / ratio))
    return z[a:a + int(round(len(x) / ratio))]


def bend(x: np.ndarray, semis: np.ndarray) -> np.ndarray:
    """Play x along a pitch curve (semitones per output sample)."""
    pos = np.concatenate([[0.0], np.cumsum(2.0 ** (semis[:-1] / 12))])
    need = int(pos[-1]) + 4
    src = loop(x, need) if need > len(x) else x[:need]
    n = _fast_len(len(src) + 64)
    up = np.fft.irfft(np.fft.rfft(src, n, axis=0), 4 * n, axis=0) * 4
    p = pos * 4
    i = p.astype(int)
    f = (p - i)[:, None] if x.ndim == 2 else p - i
    a, b, c, d = up[i - 1], up[i], up[i + 1], up[i + 2]
    return b + 0.5 * f * (c - a + f * (2 * a - 5 * b + 4 * c - d + f * (3 * (b - c) + d - a)))


def loop(x: np.ndarray, n: int, start: int = 0) -> np.ndarray:
    """n samples of a texture, repeated with equal-power crossfades."""
    xf = min(samps(0.12), len(x) // 4)
    up = np.sqrt(np.linspace(0, 1, xf))
    seam = _times(up[::-1], x[-xf:]) + _times(up, x[:xf])
    cycle = np.concatenate([seam, x[xf:-xf]])
    idx = (np.arange(n) + start) % len(cycle)
    return cycle[idx]


def smear(x: np.ndarray, n: int, win: float = 0.2, seed: int = 0) -> np.ndarray:
    """Stretch a played note into a steady stereo pad (phase-randomised overlap-add)."""
    x = x if x.ndim == 1 else x.mean(axis=1)
    size = samps(win) // 2 * 2
    hop = size // 4
    count = n // hop + 6
    src = np.concatenate([x, np.zeros(size)])
    at = np.linspace(0, max(len(x) - size, 1), count).astype(int)
    w = np.hanning(size)
    mag = np.abs(np.fft.rfft(src[at[:, None] + np.arange(size)] * w, axis=1))
    rng = np.random.default_rng(seed)
    out = np.zeros((count * hop + size, 2))
    for ch in range(2):
        y = np.fft.irfft(mag * np.exp(1j * rng.uniform(0, 2 * np.pi, mag.shape)), size, axis=1) * w
        for i in range(count):
            out[i * hop:i * hop + size, ch] += y[i]
    return out[size:size + n]


def _stft_gain(x: np.ndarray, fn, size: int = 1024) -> np.ndarray:
    """Time-varying filter: fn(frequencies, position 0..1) -> gain."""
    hop, n = size // 4, len(x)
    y = np.concatenate([np.zeros((size,) + x.shape[1:]), x, np.zeros((size + hop,) + x.shape[1:])])
    w = np.hanning(size + 1)[:-1]
    count = (len(y) - size) // hop
    idx = np.arange(size) + hop * np.arange(count)[:, None]
    f = np.maximum(np.fft.rfftfreq(size, 1 / SR), 20.0)
    where = np.clip((hop * np.arange(count) - size / 2) / max(n, 1), 0, 1)
    g = fn(f[None, :], where[:, None])
    out = np.zeros_like(y)
    for ch in range(y.shape[1]):
        z = np.fft.irfft(np.fft.rfft(y[:, ch][idx] * w, axis=1) * g, size, axis=1) * w / 1.5
        for i in range(count):
            out[i * hop:i * hop + size, ch] += z[i]
    return out[size:size + n]


def _path(points) -> tuple[np.ndarray, np.ndarray]:
    """[a, b, c] -> evenly spaced breakpoints; [[pos, value], ...] -> as given."""
    p = np.asarray(points, float)
    return (p[:, 0], p[:, 1]) if p.ndim == 2 else (np.linspace(0, 1, len(p)), p)


def sweep(x: np.ndarray, centre, octaves: float = 1.6) -> np.ndarray:
    """Band whose centre frequency follows `centre` (Hz) over the length of x."""
    xs, ys = _path(centre)
    s = octaves / 2.355
    return _stft_gain(x, lambda f, t: np.exp(-0.5 * (np.log2(f / np.exp(np.interp(t, xs, np.log(ys)))) / s) ** 2))


def open_up(x: np.ndarray, cut) -> np.ndarray:
    """High cut that follows `cut` (Hz): dark to bright, or back."""
    xs, ys = _path(cut)
    return _stft_gain(x, lambda f, t: 1 / np.sqrt(1 + (f / np.exp(np.interp(t, xs, np.log(ys)))) ** 6))


def even_out(x: np.ndarray, win: float = 0.04) -> np.ndarray:
    """Constant short-term level, so the envelope drawn on top is what is heard."""
    w = samps(win)
    p = np.convolve(np.mean(x * x, axis=1), np.hanning(w) / np.hanning(w).sum(), mode="same")
    e = np.sqrt(np.maximum(p, p.max() * 0.0025 + 1e-20))
    return _times(1 / e, x)


# ------------------------------------------------------------------------------------------------ space
def pan(x: np.ndarray, p) -> np.ndarray:
    """Equal-power pan; p is a number or a curve over the length of x, -1 left .. 1 right."""
    a = (np.clip(p, -1, 1) + 1) * np.pi / 4
    return stereo(x) * np.stack([np.cos(a), np.sin(a)], axis=-1) * math.sqrt(2)


ROOMS = {"close": (0.5, 0.6), "room": (1.1, 0.5), "hall": (2.2, 0.4), "vast": (3.2, 0.35)}


def make_room(seconds: float, damp: float, seed: int = 1) -> np.ndarray:
    """Stereo room response: highs die first, a few early reflections, no metallic ringing."""
    rng = np.random.default_rng(seed)
    n = samps(seconds * 1.25 + 0.05)
    t = np.arange(n) / SR
    out = np.zeros((n, 2))
    for lo, hi, k in ((170, 500, 1.1), (500, 2000, 1.0), (2000, 5000, 1 - 0.5 * damp), (5000, 9000, 1 - 0.8 * damp)):
        out += _times(np.exp(-6.908 * t / (seconds * k)), eq(rng.standard_normal((n, 2)), hp=lo, lp=hi))
    out = fades(out, 0.012)
    out /= np.sqrt(np.sum(out ** 2, axis=0, keepdims=True))
    for _ in range(8):
        d = rng.uniform(0.006, 0.055)
        out[samps(d), rng.integers(2)] += 0.14 * rng.choice([-1, 1]) * math.exp(-d * 18)
    return np.concatenate([np.zeros((samps(0.016), 2)), out])


def convolve(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    n = _fast_len(len(x) + len(h))
    return np.fft.irfft(np.fft.rfft(x, n, axis=0) * np.fft.rfft(h, n, axis=0), n, axis=0)[: len(x) + len(h) - 1]


def limiter_curve(x: np.ndarray, ceiling: float) -> np.ndarray:
    """Gain curve of a look-ahead peak limiter (3 ms ahead, 80 ms release)."""
    peak = np.abs(x).max(axis=1)
    need = np.minimum(1.0, ceiling / np.maximum(peak, 1e-9))
    if need.min() >= 1.0:
        return need
    look = samps(0.003)
    padded = np.concatenate([np.ones(look), need, np.ones(look)])
    hold = np.lib.stride_tricks.sliding_window_view(padded, 2 * look + 1).min(axis=1)
    rel, cur, g = math.exp(-1 / (SR * 0.08)), 1.0, hold.tolist()
    for i, v in enumerate(g):
        cur = v if v < cur else min(v, 1.0 - (1.0 - cur) * rel)
        g[i] = cur
    k = np.ones(look) / look
    smooth = np.convolve(np.concatenate([np.full(look, g[0]), g, np.full(look, g[-1])]), k, mode="same")[look:-look]
    return np.minimum(smooth, 1.0)


# ------------------------------------------------------------------------------------------------ notes
_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
SCALES = {
    "major": (0, 2, 4, 5, 7, 9, 11), "minor": (0, 2, 3, 5, 7, 8, 10), "lydian": (0, 2, 4, 6, 7, 9, 11),
    "dorian": (0, 2, 3, 5, 7, 9, 10), "mixolydian": (0, 2, 4, 5, 7, 9, 10),
    "pentatonic": (0, 2, 4, 7, 9), "minor pentatonic": (0, 3, 5, 7, 10),
}


def midi(name) -> float:
    """'C4' -> 60, 'F#5' -> 78, 'Bb3' -> 58. Numbers pass through."""
    if isinstance(name, (int, float)):
        return float(name)
    m = re.fullmatch(r"\s*([A-Ga-g])([#b♯♭]*)(-?\d)\s*", str(name))
    if not m:
        raise SheetError(f'"{name}" is not a note name (use C4, F#5, Bb3)')
    shift = sum(1 if c in "#♯" else -1 for c in m.group(2))
    return 12 * (int(m.group(3)) + 1) + _PC[m.group(1).upper()] + shift


def hz(note) -> float:
    return 440.0 * 2 ** ((midi(note) - 69) / 12)


def note_name(m: float, flats: bool = False) -> str:
    names = "C Db D Eb E F Gb G Ab A Bb B" if flats else "C C# D D# E F F# G G# A A# B"
    r = int(round(m))
    return f"{names.split()[r % 12]}{r // 12 - 1}"


def flat_key(tonic: int, scale: str) -> bool:
    """True when the key is written with flats: Bb major, not A# major."""
    up = {"minor": 3, "minor pentatonic": 3, "dorian": 10, "lydian": 7, "mixolydian": 5}.get(scale, 0)
    return (tonic + up) % 12 in (1, 3, 5, 8, 10)


def parse_key(text: str) -> tuple[int, str]:
    """'D major', 'Bb minor pentatonic', 'F' -> (pitch class, scale name)."""
    m = re.fullmatch(r"\s*([A-G][#b]?)\s*([a-z ]*)\s*", text or "")
    scale = (m.group(2).strip() or "major") if m else ""
    if not m or scale not in SCALES:
        raise SheetError(f'key "{text}" not understood; use e.g. "D major". Scales: {", ".join(SCALES)}')
    return int(midi(m.group(1) + "4")) % 12, scale


# ---------------------------------------------------------------------------------------------- library
VOICES = {
    "piano": {"notes": "piano", "feel": "upright piano: warm, human, direct"},
    "felt": {"notes": "piano", "dark": 3.0, "feel": "the same piano with muffled hammers: close, calm"},
    "harp": {"notes": "harp", "feel": "plucked harp: elegant, light"},
    "marimba": {"notes": "marimba", "feel": "wooden bars: round, friendly, reads well on phones"},
    "glock": {"notes": "glock", "feel": "glockenspiel: clear, bright, small"},
    "pizz": {"notes": "pizz", "feel": "plucked strings: nimble, witty"},
    "vibes": {"notes": "glock", "dark": 5.0, "feel": "glockenspiel played one or two octaves down: round, firm, modern"},
    "timpani": {"notes": "timpani", "feel": "low drum with a pitch: weight under a landing"},
    "strings": {"notes": "strings", "smear": 0.3, "feel": "bowed strings, no attack: breadth, support"},
    "glass": {"notes": "glock", "smear": 0.36, "feel": "glockenspiel smeared to a halo: light, technology"},
}


class Library:
    def __init__(self, root: Path = ASSETS, extra: Path | None = None):
        self.root, self.extra = root, extra
        data = json.loads((root / "library.json").read_text(encoding="utf-8"))
        self.sounds, self.voices = data["sounds"], data["voices"]
        self._cache: dict[str, np.ndarray] = {}

    def _load(self, path: Path) -> np.ndarray:
        key = str(path)
        if key not in self._cache:
            x, rate = read_audio(path)
            x = x.mean(axis=1) if x.shape[1] > 1 else x[:, 0]
            self._cache[key] = repitch(x - x.mean(), rate / SR)
        return self._cache[key]

    def sound(self, name: str) -> tuple[np.ndarray, dict]:
        """Mono samples plus description. A name from the library, or a path to your own file."""
        if name in self.sounds:
            meta = self.sounds[name]
            return self._load(self.root / meta["file"]), meta
        own = (self.extra or Path(".")) / name
        if re.search(r"\.\w{2,4}$", name) and own.is_file():
            return self._load(own), {"kind": "own"}
        near = difflib.get_close_matches(name, [*self.sounds, *VOICES], 3, 0.4)
        hint = f" Close names: {', '.join(near)}." if near else ""
        raise SheetError(f'no sound called "{name}".{hint} List them with: render_sound.py --list')

    def note(self, voice: str, pitch, hold: float | None = None, seed: int = 0) -> np.ndarray:
        """One note. Struck and plucked voices ring by themselves; smeared voices last `hold` seconds."""
        if voice not in VOICES:
            near = difflib.get_close_matches(voice, VOICES, 2, 0.4)
            raise SheetError(f'no voice called "{voice}"' + (f"; did you mean {' or '.join(near)}?" if near else f"; use {', '.join(VOICES)}"))
        cfg, f = VOICES[voice], hz(pitch)
        row = min(self.voices[cfg["notes"]]["notes"], key=lambda r: abs(math.log2(f / r["hz"])))
        x = eq(repitch(self._load(self.root / row["file"]), f / row["hz"]), hp=max(38.0, 0.6 * f))
        if "dark" in cfg:
            x = fades(eq(x, lp=min(max(cfg["dark"] * f, 900.0), 3600.0)), 0.006)
        if "smear" in cfg:
            n = samps(hold or 1.5)
            body = x[samps(0.06):] if cfg["notes"] != "strings" else x
            return fades(smear(body, n, max(cfg["smear"], min(0.5, 60 / f)), seed), min(0.12, 0.3 * n / SR), min(0.5, 0.5 * n / SR))
        if hold:
            x = fades(x[: samps(hold + 0.12)], 0.0, 0.12)
        return x


def attack(x: np.ndarray) -> int:
    """Sample index where a one-shot is heard to start."""
    e = np.abs(x[: samps(0.12)] if x.ndim == 1 else x[: samps(0.12)].mean(axis=1))
    return int(np.argmax(e >= 0.4 * e.max())) if len(e) and e.max() > 0 else 0


# ------------------------------------------------------------------------------------------ sound sheet
_COMMON = {"for", "level", "pan", "room", "hp", "lp"}
ACTIONS = {
    "hit": _COMMON | {"at", "note", "notes", "semis", "length", "reverse"},
    "run": _COMMON | {"at", "every", "count", "from", "to", "pace", "times", "along", "step", "notes", "semis", "levels", "length", "loose"},
    "whoosh": _COMMON | {"at", "from", "peak", "to", "band", "octaves", "semis", "open", "follow"},
    "rise": _COMMON | {"from", "to", "notes", "semis", "bright", "gap"},
    "bed": _COMMON | {"from", "to", "fade"},
    "tone": _COMMON | {"from", "to", "notes", "semis", "shape", "bright", "follow"},
}
LEVELS = {"hit": -3.0, "run": -9.0, "whoosh": -8.0, "rise": -9.0, "bed": -26.0, "tone": -13.0}
SENDS = {"hit": -12.0, "run": -10.0, "whoosh": -12.0, "rise": -14.0, "bed": None, "tone": -8.0}
SHEET_KEYS = {"title", "duration", "speed", "motion", "form", "key", "room", "loudness", "soften", "duck", "marks", "landing", "motif", "sfx", "notes"}
MOTIF_KEYS = {"voice", "notes", "chord", "room", "level", "idea", "about"}


def _check_keys(where: str, given, allowed) -> None:
    for k in given:
        if k not in allowed:
            near = difflib.get_close_matches(k, allowed, 1, 0.5)
            raise SheetError(f'{where}: unknown field "{k}"' + (f' (did you mean "{near[0]}"?)' if near else f"; allowed: {', '.join(sorted(allowed))}"))


def _between(value, count: int) -> np.ndarray:
    """A number, a [first, last] ramp, or one value per item."""
    v = np.atleast_1d(np.asarray(value, float))
    if len(v) == count:
        return v
    if len(v) not in (1, 2):
        raise SheetError(f"give one value, a [first, last] pair, or exactly {count} values; got {len(v)}")
    return np.linspace(v[0], v[-1], count)


class Sheet:
    def __init__(self, data: dict, base: Path = Path(".")):
        _check_keys("sheet", data, SHEET_KEYS)
        if "duration" not in data:
            raise SheetError('sheet: "duration" (ms, the length of the animation) is missing')
        self.data, self.base = data, base
        self.duration = float(data["duration"])
        self.speed = float(data.get("speed", 1.0))
        self.tonic, self.scale = parse_key(data.get("key", "C major"))
        self.motion = None
        if data.get("motion"):
            path = base / data["motion"]
            if not path.is_file():
                raise SheetError(f"motion map {path} not found; create it with scripts/measure_motion.py")
            self.motion = json.loads(path.read_text(encoding="utf-8"))
        self.marks = {}
        for k, v in data.get("marks", {}).items():
            self.marks[k] = self._measured(v, k) if isinstance(v, str) else float(v)
        room = data.get("room", "room")
        if isinstance(room, str):
            if room not in ROOMS:
                raise SheetError(f'room "{room}" unknown; use {", ".join(ROOMS)} or {{"seconds": 1.8, "damp": 0.4, "amount": 0}}')
            room = dict(zip(("seconds", "damp"), ROOMS[room]))
        _check_keys("room", room, {"seconds", "damp", "amount"})
        self.room = {"seconds": 1.1, "damp": 0.5, "amount": 0.0, **room}

    def name(self, note: float) -> str:
        return note_name(note, flat_key(self.tonic, self.scale))

    # time ---------------------------------------------------------------------------------------
    def ms(self, value, where: str = "") -> float:
        """A number, or a mark name with an optional offset: "sun", "sun+40", "dot-120"."""
        if isinstance(value, (int, float)):
            return float(value)
        m = re.fullmatch(r"\s*(.+?)\s*(?:([+-])\s*(\d+(?:\.\d+)?))?\s*", str(value))
        if m and m.group(1) in self.marks:
            return self.marks[m.group(1)] + float((m.group(2) or "+") + (m.group(3) or "0"))
        raise SheetError(f'{where}: "{value}" is neither milliseconds nor a mark. Marks: {", ".join(self.marks) or "none"}')

    def sec(self, value, where: str = "") -> float:
        return self.ms(value, where) / 1000.0 / self.speed

    def _measured(self, text: str, mark: str) -> float:
        """"#sun.over", "#dot.land-20": an event from the motion map, so the sound moves with the picture."""
        m = re.fullmatch(r"#(.+)\.([a-z]+)\s*(?:([+-])\s*(\d+(?:\.\d+)?))?", text.strip())
        events = (self.motion or {"parts": {}})["parts"].get(m.group(1), {}).get("events", {}) if m else {}
        if not m or m.group(2) not in events:
            known = f"it has {', '.join(events)}" if events else "use ms, or \"#part.event\" with a \"motion\" map in the sheet"
            raise SheetError(f'mark "{mark}": cannot read "{text}"; {known}')
        return events[m.group(2)] + float((m.group(3) or "+") + (m.group(4) or "0"))

    # motion --------------------------------------------------------------------------------------
    def curve(self, part, name: str, where: str):
        """Measured movement as a function of time in ms. `part` is an id, or {"t": [...], "x": [...], ...}."""
        if isinstance(part, dict):
            t, rows = part["t"], part
        else:
            key = str(part).lstrip("#")
            if not self.motion:
                raise SheetError(f'{where}: "{part}" needs "motion": "<motion_map.json>" in the sheet (scripts/measure_motion.py)')
            if key not in self.motion["parts"]:
                raise SheetError(f'{where}: no part "{part}" in the motion map; parts: {", ".join(self.motion["parts"])}')
            t, rows = np.arange(len(self.motion["parts"][key]["x"])) * self.motion["step"], self.motion["parts"][key]
        if name == "speed" and "speed" not in rows:
            v = np.hypot(np.gradient(np.asarray(rows["x"], float), t), np.gradient(np.asarray(rows["y"], float), t))
            rows = {"speed": v / max(v.max(), 1e-9)}
        if name not in rows:
            raise SheetError(f'{where}: "{part}" has no curve "{name}"; it has {", ".join(k for k in rows if isinstance(rows[k], list))}')
        t, v = np.asarray(t, float), np.asarray(rows[name], float)
        return lambda q: np.interp(q, t, v)

    def pan_at(self, value, t_ms: float, where: str) -> float:
        """A number, or a part id: the sound then sits where that part is."""
        if isinstance(value, str):
            return float(np.clip((self.curve(value, "x", where)(t_ms) - 0.5) * 1.5, -0.8, 0.8))
        return float(value)


# ---------------------------------------------------------------------------------------------- builders
class Clip:
    """Audio plus the time (seconds) at which its first sample plays."""

    def __init__(self, x: np.ndarray, start: float, hits: list[dict] | None = None):
        self.x, self.start, self.hits = stereo(x), start, hits or []


def _layers(value) -> list[tuple[str, float]]:
    """"pop", ["pop", "click"], ["pop", ["click", -6]] -> [(name, relative dB)]."""
    items = [value] if isinstance(value, str) else value
    return [(i, 0.0) if isinstance(i, str) else (i[0], float(i[1])) for i in items]


def _one_shot(lib: Library, sheet: Sheet, name: str, note, semis: float, length: float | None) -> np.ndarray:
    """A library sound or a voice, tuned if it has a pitch."""
    if name in VOICES and name not in lib.sounds:
        return lib.note(name, note if note is not None else 60 + sheet.tonic, length)
    x, meta = lib.sound(name)
    if meta.get("hz"):
        base = 69 + 12 * math.log2(meta["hz"] / 440)
        if note is not None:                       # nearest octave of the asked note, so the sound keeps its size
            target = midi(note)
            target += 12 * round((base - target) / 12)
        elif semis:
            target = base
        else:                                      # not asked: settle on the closest tonic or fifth of the key
            near = [p + 12 * round((base - p) / 12) for p in (sheet.tonic, sheet.tonic + 7)]
            target = min(near, key=lambda p: abs(p - base))
        x = eq(repitch(x, 2 ** ((target - base) / 12)), hp=0.5 * hz(target))
    elif note is not None:
        raise SheetError(f'"{name}" has no definite pitch: use "semis" instead of a note')
    elif meta.get("kind") != "own":                # lows are kept for the sounds that are meant to be low
        x = eq(x, hp=90)
    if semis:
        x = repitch(x, 2 ** (semis / 12))
    if length:
        x = fades(x[: samps(length)], 0.0, min(0.6 * length, 0.15))
    return x


def _stack(parts: list[tuple[np.ndarray, float]]) -> tuple[np.ndarray, int]:
    """Layer one-shots with their attacks on the same sample, each at a heard level (dB)."""
    lead = max(attack(x) for x, _ in parts)
    n = max(lead - attack(x) + len(x) for x, _ in parts)
    out = np.zeros(n)
    for x, level in parts:
        i = lead - attack(x)
        out[i:i + len(x)] += x * gain(level - loudest(x))
    return out, lead


def build_hit(lib, sheet, ev, where, rng) -> Clip:
    at = sheet.sec(ev["at"], where)
    length = ev["length"] / 1000 / sheet.speed if "length" in ev else None
    notes = ev.get("notes") or [ev.get("note")]
    parts = []
    for name, level in _layers(ev["hit"]):
        tuned = name in VOICES and name not in lib.sounds or lib.sound(name)[1].get("hz")
        for k, nt in enumerate(notes if tuned else notes[:1]):
            parts.append((_one_shot(lib, sheet, name, nt if tuned else None, float(ev.get("semis", 0)), length), level - 1.5 * k))
    x, lead = _stack(parts)
    if ev.get("reverse"):                          # played backwards, ending on `at`
        x = fades(x[::-1], 0.01, 0.002)
        return Clip(x, at - len(x) / SR)
    return Clip(pan(x, sheet.pan_at(ev.get("pan", 0), sheet.ms(ev["at"], where), where)), at - lead / SR, [{"at": at}])


def _run_times(sheet, ev, where, rng) -> list[float]:
    """Milliseconds of every step."""
    if "times" in ev:
        return [sheet.ms(t, where) for t in ev["times"]]
    if "along" in ev:                              # one step every `step` units of a measured movement
        part, _, name = str(ev["along"]).rpartition(".")
        t = np.arange(0, sheet.duration + 1, 1.0)
        v = sheet.curve(part, name, where)(t)
        lo, hi = (sheet.ms(ev.get(k, d), where) for k, d in (("from", 0), ("to", sheet.duration)))
        way = np.concatenate([[0.0], np.cumsum(np.abs(np.diff(v)))])
        way -= way[int(np.clip(lo, 0, len(t) - 1))]
        marks = np.arange(ev["step"], way[int(np.clip(hi, 0, len(t) - 1))] + 1e-9, ev["step"])
        return [float(t[int(np.argmax(way >= m - 1e-9))]) for m in marks]
    if "every" in ev:
        t0 = sheet.ms(ev["at"], where)
        return [t0 + i * float(ev["every"]) for i in range(int(ev["count"]))]
    if not {"from", "to", "count"} <= set(ev):
        raise SheetError(f'{where}: a run needs "times", or "at"+"every"+"count", or "from"+"to"+"count", or "along"+"step"')
    a, b, u = sheet.ms(ev["from"], where), sheet.ms(ev["to"], where), np.linspace(0, 1, int(ev["count"]))
    pace = ev.get("pace", "even")
    if pace not in ("even", "faster", "slower", "scatter"):
        raise SheetError(f'{where}: pace is "even", "faster", "slower" or "scatter"')
    u = {"even": u, "faster": 1 - (1 - u) ** 0.55, "slower": u ** 1.8, "scatter": np.sort(rng.random(len(u)))}[pace]
    return list(a + (b - a) * u)


def build_run(lib, sheet, ev, where, rng) -> Clip:
    times = _run_times(sheet, ev, where, rng)
    n = len(times)
    if not n:
        raise SheetError(f"{where}: this run has no steps")
    names = [name for name, _ in _layers(ev["run"])]
    notes = ev.get("notes")
    semis, levels = _between(ev.get("semis", 0), n), _between(ev.get("levels", 0), n)
    where_pan = ev.get("pan", 0)
    pans = [sheet.pan_at(where_pan, t, where) for t in times] if isinstance(where_pan, str) else _between(where_pan, n)
    loose = float(ev.get("loose", 1.0))
    length = ev["length"] / 1000 / sheet.speed if "length" in ev else None
    shots, hits = [], []
    for i, t in enumerate(times):
        note = notes[i % len(notes)] if notes else None
        x = _one_shot(lib, sheet, names[i % len(names)], note, float(semis[i]) + (0 if note else loose * rng.uniform(-0.25, 0.25)), length)
        x = x * gain(levels[i] + loose * rng.uniform(-0.8, 0.8) - loudest(x))
        shots.append((pan(x, pans[i]), t / 1000 / sheet.speed - attack(x) / SR))
        hits.append({"at": t / 1000 / sheet.speed})
    start = min(s for _, s in shots)
    out = np.zeros((max(samps(s - start) + len(x) for x, s in shots), 2))
    for x, s in shots:
        i = samps(s - start)
        out[i:i + len(x)] += x
    return Clip(out, start, hits)


def _follow(sheet, ev, where, t_ms):
    """Curves taken from the picture: level from speed, pan from x, brightness and pitch from height."""
    f = ev["follow"]
    spec = {"level": "speed", "pan": "x", "bright": "y"} | ({"part": f} if isinstance(f, str) or "t" in f else f)
    _check_keys(f"{where} follow", spec, {"part", "level", "pan", "bright", "pitch"})
    part = spec["part"]
    get = lambda name: sheet.curve(part, name, where)(t_ms)
    out = {}
    if spec["level"]:
        v = np.clip(get(spec["level"]), 0, None)
        out["level"] = np.clip(v / max(v.max(), 1e-9), 0, 1) ** 0.6
    if spec["pan"]:
        out["pan"] = np.clip((get(spec["pan"]) - 0.5) * 1.6, -0.85, 0.85)
    for key in ("bright", "pitch"):
        if spec.get(key):
            v = get(spec[key]) * (-1 if spec[key] == "y" else 1)   # y grows downwards on screen
            out[key] = (v - v.min()) / max(v.max() - v.min(), 1e-9)
            out[key + "_first"] = out[key][0]
    return out


def _span(sheet, ev, where) -> tuple[float, float]:
    if "from" not in ev or "to" not in ev:
        raise SheetError(f'{where}: "from" and "to" are needed')
    a, b = sheet.sec(ev["from"], where), sheet.sec(ev["to"], where)
    if b - a < 0.02:
        raise SheetError(f'{where}: "to" must come after "from"')
    return a, b


def _texture(lib, names, n: int, rng) -> np.ndarray:
    """Stereo noise bed from recordings: left and right read different places, spectrum levelled."""
    out = np.zeros((n, 2))
    for name, level in _layers(names):
        x, _ = lib.sound(name)
        spec = np.fft.rfft(x)
        f = np.fft.rfftfreq(len(x), 1 / SR)
        grid = np.geomspace(60, 12000, 40)
        mag = np.array([np.sqrt(np.mean(np.abs(spec[(f >= g * 0.84) & (f < g * 1.19)]) ** 2) + 1e-12) for g in grid])
        flat = np.interp(np.log(np.maximum(f, 20)), np.log(grid), np.log(mag.max() / mag))
        y = np.fft.irfft(spec * np.exp(np.minimum(flat, math.log(gain(26)))) * ((f > 60) & (f < 13000)), len(x))
        y = np.stack([loop(y, n, int(rng.integers(len(y)))) for _ in range(2)], axis=1)
        out += y * gain(level) / max(np.sqrt(np.mean(y ** 2)), 1e-9)
    return out


def _bump(n: int, peak: float, up: float = 2.2, down: float = 1.5) -> np.ndarray:
    """0 -> 1 -> 0 with the top at `peak` (0..1) and no corners."""
    u = np.linspace(0, 1, n)
    rise = np.sin(np.pi / 2 * np.clip(u / max(peak, 1e-3), 0, 1)) ** up
    fall = np.cos(np.pi / 2 * np.clip((u - peak) / max(1 - peak, 1e-3), 0, 1)) ** down
    return rise * fall


def build_whoosh(lib, sheet, ev, where, rng) -> Clip:
    names = _layers(ev["whoosh"])
    kind = lib.sound(names[0][0])[1].get("kind")
    if kind in ("whoosh", "own") and "follow" not in ev:         # a recorded pass-by: its loudest moment lands on `peak`
        x, _ = lib.sound(names[0][0])
        ratio = 2 ** (float(ev.get("semis", 0)) / 12)
        if "from" in ev and "to" in ev:
            a, b = _span(sheet, ev, where)
            ratio *= float(np.clip(len(x) / SR / (b - a), 0.6, 1.7))
        x = repitch(x, ratio)
        p = _moving_power(x, 0.03)
        top = int(np.argmax(p)) + samps(0.015)
        at = ev.get("peak", ev.get("at"))
        if at is None:
            raise SheetError(f'{where}: say where the whoosh is loudest with "peak"')
        ends = _between(ev.get("pan", 0), 2)
        x = pan(x, np.linspace(ends[0], ends[1], len(x)))
        start = sheet.sec(at, where) - top / SR
        if start < 0:
            x, start = fades(x[samps(-start):], 0.006), 0.0
        return Clip(x, start)
    a, b = _span(sheet, ev, where)
    n = samps(b - a)
    t_ms = np.linspace(a, b, 400) * 1000 * sheet.speed
    x = _texture(lib, ev["whoosh"], n + 1, rng)[:n]
    band = _path(ev.get("band", [350, 1900, 650]))
    u = np.linspace(0, 1, 400)
    if "follow" in ev:
        f = _follow(sheet, ev, where, t_ms)
        if "bright" in f:
            lo, hi = band[1].min(), band[1].max()
            band = (u, lo * (hi / lo) ** f["bright"])
        level, place = f.get("level", np.ones(400)), f.get("pan", np.zeros(400))
        edge = np.minimum(1, np.minimum(u * (b - a), (1 - u) * (b - a)) / 0.03)
        env = np.interp(np.linspace(0, 1, n), u, level * edge)
        place = np.interp(np.linspace(0, 1, n), u, place)
    else:
        peak = (sheet.sec(ev["peak"], where) - a) / (b - a) if "peak" in ev else 0.68
        if not 0 <= peak <= 1:
            raise SheetError(f'{where}: "peak" is outside "from".."to"')
        if len(band[1]) == 3 and np.allclose(band[0], [0, 0.5, 1]):
            band = (np.array([0, peak, 1]), band[1])
        env = _bump(n, peak)
        ends = _between(ev.get("pan", 0), 2)
        place = np.linspace(ends[0], ends[1], n)
    x = even_out(sweep(x, np.stack(band, axis=1), float(ev.get("octaves", 1.6))))
    if ev.get("open"):                             # grows from the centre to full width
        w = np.linspace(0, 1, n)[:, None] ** 0.7
        mid = x.mean(axis=1, keepdims=True) * math.sqrt(2)
        x = mid * np.cos(w * np.pi / 2) + x * np.sin(w * np.pi / 2)
    return Clip(pan(_times(env, x), place), a)


def build_rise(lib, sheet, ev, where, rng) -> Clip:
    """A swell that ends exactly on `to`, with a sliver of silence before the thing it leads to."""
    a, b = _span(sheet, ev, where)
    b -= float(ev.get("gap", 12)) / 1000
    n = samps(b - a)
    name = _layers(ev["rise"])[0][0]
    if "notes" in ev or name in VOICES:            # the chord itself, reverberated and played backwards
        x = np.zeros(samps(1.6))
        for k, nt in enumerate(ev.get("notes") or [60 + sheet.tonic]):
            y = lib.note(name, nt, 0.4 if "smear" in VOICES.get(name, {}) else None)
            y = y.mean(axis=1) if y.ndim == 2 else y
            x[: len(y)] += fit(y, len(x))[: len(y)] * gain(-loudest(y) - 1.5 * k)
        wet = convolve(stereo(x), make_room(1.6, 0.3, 3))
        x = eq(fit(wet * 0.8 + fit(stereo(x), len(wet)), n)[::-1], hp=180)
        x = _times(np.linspace(0, 1, n) ** 1.2, x)
    else:
        raw, meta = lib.sound(name)
        if meta.get("kind") == "texture":
            x = _texture(lib, ev["rise"], n, rng)
            x = _times(np.linspace(0, 1, n) ** 2.4, even_out(open_up(x, ev.get("bright", [400, 9000]))))
        else:                                      # a recorded swell or a one-shot turned round
            y = raw if meta.get("kind") == "rise" else raw[::-1]
            x = stereo(y[-n:] if len(y) >= n else np.concatenate([np.zeros(n - len(y)), y]))
    if "semis" in ev:
        s = _between(ev["semis"], 2)
        x = bend(x, np.linspace(s[0], s[1], n))
    ends = _between(ev.get("pan", 0), 2)
    return Clip(pan(fades(x, min(0.03, 0.2 * n / SR), 0.004), np.linspace(ends[0], ends[1], n)), a)


def build_bed(lib, sheet, ev, where, rng) -> Clip:
    a, b = _span(sheet, ev, where)
    fade = _between(ev.get("fade", [250, 500]), 2) / 1000
    x = _texture(lib, ev["bed"], samps(b - a), rng)
    return Clip(fades(x, min(fade[0], (b - a) / 2), min(fade[1], (b - a) / 2)), a)


def build_tone(lib, sheet, ev, where, rng) -> Clip:
    a, b = _span(sheet, ev, where)
    n = samps(b - a)
    voice = _layers(ev["tone"])[0][0]
    x = np.zeros((n, 2))
    glide = None
    u = np.linspace(0, 1, n)
    f = _follow(sheet, ev, where, np.linspace(a, b, 400) * 1000 * sheet.speed) if "follow" in ev else {}
    grid = np.linspace(0, 1, 400)
    if "semis" in ev:
        s = _between(ev["semis"], 2)
        glide = (s[0] + (s[1] - s[0]) * (np.interp(u, grid, f["pitch"]) if "pitch" in f else u))
    if voice not in VOICES:
        raise SheetError(f'{where}: a tone needs a voice ({", ".join(VOICES)}), not "{voice}"')
    for k, nt in enumerate(ev.get("notes") or [60 + sheet.tonic]):
        y = lib.note(voice, nt, None if "smear" not in VOICES[voice] else (b - a) * 2 + 0.5, seed=k)
        y = smear(y[samps(0.05):], samps((b - a) * 2 + 0.5), 0.22, seed=k) if y.ndim == 1 else y
        y = y[samps(0.13):]
        y = bend(y, glide) if glide is not None else fit(y, n)
        x += y * gain(-loudest(y) - 1.0 * k)
    if "bright" in ev:
        lo, hi = _between(ev["bright"], 2)
        x = open_up(x, np.stack([grid, lo * (hi / lo) ** f["bright"]], axis=1)) if "bright" in f else open_up(x, ev["bright"])
    if "level" in f and "shape" not in ev:
        env = np.interp(u, grid, f["level"])
    else:
        xs, ys = _path(ev.get("shape", [[0, 0], [0.25, 1], [0.7, 0.8], [1, 0]]))
        env = np.interp(u, xs, ys)
    x = fades(_times(env, x), min(0.03, 0.2 * (b - a)), min(0.08, 0.3 * (b - a)))
    place = np.interp(u, grid, f["pan"]) if "pan" in f and "pan" not in ev else np.interp(u, [0, 1], _between(ev.get("pan", 0), 2))
    return Clip(pan(x, place), a)


BUILDERS = {"hit": build_hit, "run": build_run, "whoosh": build_whoosh, "rise": build_rise, "bed": build_bed, "tone": build_tone}


# ------------------------------------------------------------------------------------------------- motif
def motif_notes(sheet: Sheet) -> list[dict]:
    """Notes of the motif in order: {"at" seconds, "note" midi, "level", "hold" seconds or None}."""
    motif = sheet.data.get("motif")
    if not motif:
        return []
    _check_keys("motif", motif, MOTIF_KEYS)
    out = []
    for i, n in enumerate(motif.get("notes", [])):
        n = n if isinstance(n, dict) else {"note": n[0], "at": n[1], **({"level": n[2]} if len(n) > 2 else {})}
        _check_keys(f"motif note {i + 1}", n, {"at", "note", "level", "hold", "pan"})
        out.append({"at": sheet.sec(n["at"], f"motif note {i + 1}"), "note": midi(n["note"]), "level": float(n.get("level", 0)),
                    "hold": n["hold"] / 1000 / sheet.speed if "hold" in n else None, "pan": n.get("pan", 0), "ms": sheet.ms(n["at"])})
    if not out:
        raise SheetError('motif: "notes" is empty')
    return sorted(out, key=lambda n: n["at"])


def build_motif(lib: Library, sheet: Sheet) -> list[Clip]:
    """Melody clips first, then the chord that supports it."""
    motif, clips = sheet.data["motif"], []
    voices = [v.strip() for v in motif.get("voice", "piano").split("+")]
    for n in motif_notes(sheet):
        parts = []
        for k, v in enumerate(voices):             # "marimba+glock": the second voice colours the first
            y = lib.note(v, n["note"], n["hold"] or (1.6 if "smear" in VOICES.get(v, {}) else None))
            parts.append((y.mean(axis=1) if y.ndim == 2 else y, n["level"] - 7.0 * k))
        x, lead = _stack(parts)
        clips.append(Clip(pan(x, sheet.pan_at(n["pan"], n["ms"], "motif")), n["at"] - lead / SR, [{"at": n["at"], "note": n["note"]}]))
    chords = motif.get("chord") or []
    for c in [chords] if isinstance(chords, dict) else chords:
        _check_keys("motif chord", c, {"at", "notes", "voice", "hold", "level", "attack"})
        hold = float(c.get("hold", 1400)) / 1000 / sheet.speed
        voice = c.get("voice", "strings")
        for k, nt in enumerate(c["notes"]):
            y = lib.note(voice, nt, hold if "smear" in VOICES.get(voice, {}) or "hold" in c else None, seed=k + 1)
            lead = 0 if y.ndim == 2 else attack(y)
            if "attack" in c:
                y = fades(y, c["attack"] / 1000)
            y = y * gain(float(c.get("level", -10)) - 1.5 * k - loudest(y))
            clips.append(Clip(y, sheet.sec(c["at"], "motif chord") - lead / SR))
    return clips


# --------------------------------------------------------------------------------------------- the mix
class Mix:
    """What render() returns: mastered stems that sum to `full`, and what is needed to check them."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


def _place(bus: np.ndarray, clip: Clip, x: np.ndarray) -> None:
    i = int(round(clip.start * SR))
    if i < 0:
        x, i = x[-i:], 0
    m = min(len(x), len(bus) - i)
    if m > 0:
        bus[i:i + m] += x[:m]


def master(stems: dict[str, np.ndarray], target: float, ceiling: float = -1.0) -> tuple[dict, dict]:
    """Loudness, then a limiter, then the true-peak ceiling. One gain curve for all stems, so they still sum."""
    mix = sum(stems.values())
    level = lufs(mix)
    if level < -100:
        raise SheetError("the sheet renders to silence")
    g = gain(target - level)
    over = to_db(np.abs(mix).max() * g) - (ceiling - 0.3)
    g *= gain(min(0.0, 6.0 - over))                # never ask the limiter for more than 6 dB
    curve = g * limiter_curve(mix * g, gain(ceiling - 0.3))
    tp = true_peak(_times(curve, mix))
    curve = curve * gain(min(0.0, ceiling - tp))
    out = {k: _times(curve, v) for k, v in stems.items()}
    full = sum(out.values())
    return out, {"lufs": round(lufs(full), 1), "true_peak_db": round(true_peak(full), 1), "limiter_db": round(to_db(g / curve.min()), 1)}


def render(data: dict, base: Path = Path("."), library: Library | None = None) -> Mix:
    sheet = Sheet(data, base)
    lib = library or Library(extra=base)
    end = sheet.duration / 1000 / sheet.speed
    n = samps(end + 1.5 + 1.2 * sheet.room["seconds"] + 1.5)
    buses = {k: np.zeros((n, 2)) for k in ("sfx", "motif")}
    sends = {k: np.zeros((n, 2)) for k in ("sfx", "motif")}
    held = np.zeros((n, 2))                        # sustained SFX, which duck under the motif
    held_send = np.zeros((n, 2))
    cues = []

    melody = np.zeros((n, 2))
    if data.get("motif"):
        clips = build_motif(lib, sheet)
        send = float(data["motif"].get("room", -7)) + sheet.room["amount"]
        level = float(data["motif"].get("level", 0))
        for c in clips:
            x = c.x * REF * gain(level)
            _place(buses["motif"], c, x)
            _place(sends["motif"], c, x * gain(send))
            if c.hits:
                _place(melody, c, x)
                cues.append({"bus": "motif", "action": "note", "at": c.hits[0]["at"], "note": c.hits[0]["note"], "for": ""})

    for i, ev in enumerate(data.get("sfx", [])):
        acts = [k for k in ACTIONS if k in ev]
        if len(acts) != 1:
            raise SheetError(f"sfx[{i}]: needs exactly one of {', '.join(ACTIONS)}; has {acts or 'none'}")
        act = acts[0]
        where = f'sfx[{i}] {act} "{ev.get("for", ev[act])}"'
        _check_keys(where, ev, ACTIONS[act] | {act})
        needs = {"hit": ("at",)}.get(act, ())
        for k in needs:
            if k not in ev:
                raise SheetError(f'{where}: "{k}" is missing')
        rng = np.random.default_rng(zlib.crc32(f"{data.get('title', '')}/{i}/{act}".encode()))
        clip = BUILDERS[act](lib, sheet, ev, where, rng)
        x = eq(clip.x, hp=float(ev.get("hp", 0)), lp=float(ev.get("lp", 0)))
        x = x * REF * gain(float(ev.get("level", LEVELS[act])) - loudest(x))
        send = ev.get("room", SENDS[act])
        sustained = act in ("whoosh", "rise", "bed", "tone")
        _place(held if sustained else buses["sfx"], clip, x)
        if send is not None:
            _place(held_send if sustained else sends["sfx"], clip, x * gain(float(send) + sheet.room["amount"]))
        cues.append({"bus": "sfx", "action": act, "for": ev.get("for", ""), "sound": ev[act], "start": max(0.0, clip.start),
                     "end": clip.start + len(clip.x) / SR, "at": [h["at"] for h in clip.hits]})

    duck = float(data.get("duck", 4))
    if duck and melody.any():
        p = np.convolve(_moving_power(melody, 0.02), np.hanning(samps(0.12)) / np.hanning(samps(0.12)).sum(), mode="same")
        e = fit(np.sqrt(p / p.max()), n)
        g = 1 - (1 - gain(-duck)) * np.clip(e * 1.6, 0, 1)
        held, held_send = _times(g, held), _times(g, held_send)
    buses["sfx"] += held
    sends["sfx"] += held_send

    room = make_room(sheet.room["seconds"], sheet.room["damp"])
    soften = float(data.get("soften", 13500))
    stems = {}
    for k in buses:
        x = buses[k]
        if sends[k].any():
            x = x + fit(convolve(sends[k], room), n)
        stems[k] = eq(x, hp=28, lp=soften)
    mix = stems["sfx"] + stems["motif"]
    if not mix.any():
        raise SheetError("the sheet has no motif and no sfx")

    # Let it ring: stop only where the sound itself has died away, never at the end of the animation.
    p = _moving_power(mix, 0.03)
    live = np.nonzero(p > p.max() * 10 ** (-6.0))[0]
    stop = min(n, max(samps(end), int(live[-1]) + samps(0.12)))
    stems = {k: fades(v[:stop], 0.0, 0.12) for k, v in stems.items()}
    out, stats = master(stems, float(data.get("loudness", -18)))
    return Mix(sfx=out["sfx"], motif=out["motif"], full=out["sfx"] + out["motif"], cues=cues, sheet=sheet, stats=stats, seconds=stop / SR, end=end)


def write_midi(path: Path, notes: list[dict], title: str = "motif") -> None:
    """The motif as a MIDI file (120 bpm grid, exact times), for a composer or a DAW."""
    def var(v: int) -> bytes:
        out = [v & 127]
        while v > 127:
            v >>= 7
            out.append(v & 127 | 128)
        return bytes(reversed(out))
    t0, ev = notes[0]["at"], []
    for i, n in enumerate(notes):
        a = int(round((n["at"] - t0) * 960))
        later = [m["at"] for m in notes[i + 1:] if m["at"] > n["at"] + 0.01]
        b = int(round(((later[0] if later else n["at"] + 1.2) - t0) * 960))
        p, vel = int(round(n["note"])), int(np.clip(96 + 3 * n.get("level", 0), 30, 120))
        ev += [(a, 1, bytes([0x90, p, vel])), (max(b, a + 40), 0, bytes([0x80, p, 0]))]
    name = title.encode("utf-8")[:100]
    track, last = b"\x00\xff\x03" + var(len(name)) + name + b"\x00\xff\x51\x03\x07\xa1\x20", 0
    for t, _, msg in sorted(ev):
        track += var(t - last) + msg
        last = t
    track += b"\x00\xff\x2f\x00"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + b"MTrk" + struct.pack(">I", len(track)) + track)
